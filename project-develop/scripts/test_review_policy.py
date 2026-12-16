"""Exercise the public runner and a persistent ledger without any model traffic."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import architect_run as runner
from review_policy import policy


class ReviewPolicyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / 'state'
        self.home.mkdir()
        self.db = self.home / 'workflow-architect.sqlite'
        self.source = self.root / 'service.py'
        self.source.write_text('version = 0')
        self.neighbor = self.root / 'neighbor.txt'
        self.neighbor.write_text('neighbor data' * 500)
        self.proof = self.root / 'test.log'
        self.proof.write_text('original proof')
        self.enterContext(patch.object(runner, 'home', return_value=self.home))
        self.launch = self.enterContext(patch.object(runner, 'launch_cli'))
        self.config = self.home / 'workflow-budget.toml'

    def review(self, version, issue=None, resolved=(), severity='P2', gaps=(), response_fields=None, **kwargs):
        self.source.write_text(f'version = {version}')
        findings = [dict(id=issue, severity=severity, detail=f'trigger at revision {version}')] if issue else []
        response = dict(disposition='passed', findings=findings, gaps=list(gaps),
                        evidence=['test.log'], resolved=list(resolved), cleared=['neighbor.txt', 'test.log'],
                        coverage=dict(business='first save', regression='isolation', tests='read back'))
        response.update(response_fields or {})
        self.launch.return_value = dict(thread=str(uuid4()), answer=json.dumps(response),
                                        usage=dict(input_tokens=1000, cached_input_tokens=500, output_tokens=100))
        return runner.execute(self.root, 'stable', 'review' if not version else 'recheck',
                              ['service.py', 'neighbor.txt'], 'Review changes',
                              authors=['author'], evidence=['test.log'], **kwargs)

    def test_default_progress_continues_past_former_time_and_token_caps(self):
        self.review(0, 'first')
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute('UPDATE review_usage SET tokens=950000, seconds=5000')
        for n, risk in enumerate(('normal', 'complex', 'critical'), 1):
            self.proof.write_text(f'fixed case {n}')
            with patch.object(runner.time, 'monotonic', side_effect=[0, 2]):
                r = self.review(n, resolved=['first'] if n == 1 else [], risk=risk)
            b = r['budget']
            self.assertIsNone(b['availableSeconds'])
            self.assertIsNone(b['availableTokens'])
            self.assertFalse(b['exhausted'])
            self.assertEqual(b['totalTokens'], 950000 + n * 1100)
            self.assertEqual(b['totalSeconds'], 5000 + n * 2)
            self.assertEqual(b['timeout'], policy(risk=risk)['timeout_seconds'])
        self.assertEqual(self.launch.call_count, 4)

    def test_actual_usage_spike_warns_without_blocking_valid_progress(self):
        self.review(0, 'first')
        def spike(*args, **kwargs):
            self.launch.return_value['usage']['input_tokens'] = 120000
            return self.launch.return_value
        self.launch.side_effect = spike
        r = self.review(1, resolved=['first'])
        self.assertTrue(r['budget']['usageSpike'])
        self.assertTrue(r['budget']['warning'])
        self.assertFalse(r['budget']['exhausted'])
        self.launch.side_effect = None
        self.assertEqual(self.review(2)['disposition'], 'passed')

    def test_renaming_blocker_does_not_create_progress(self):
        self.review(0, 'first')
        def renamed(*args, **kwargs):
            reply = json.loads(self.launch.return_value['answer'])
            reply['findings'][0]['detail'] = 'Trigger   at revision 0'
            return dict(self.launch.return_value, answer=json.dumps(reply))
        self.launch.side_effect = renamed
        self.review(1, 'another-id', ['first'])
        self.launch.side_effect = None
        self.proof.write_text('updated proof')
        with self.assertRaisesRegex(runner.Blocked, 'recurred|renamed'):
            self.review(2)
        self.assertEqual(self.launch.call_count, 2)

    def test_advisory_only_request_cannot_drive_repeated_reviews(self):
        fields = dict(disposition='changes_required')
        self.assertEqual(self.review(0, 'style', severity='P3', response_fields=fields)['disposition'], 'passed')
        self.assertEqual(self.review(1, response_fields=fields)['disposition'], 'changes_required')
        with self.assertRaisesRegex(runner.Blocked, 'actionable'):
            self.review(2)
        self.assertEqual(self.launch.call_count, 2)

    def test_scoped_resolution_records_progress_and_replays_with_open_gaps(self):
        self.review(0, 'save')
        result = self.review(1, 'copy', gaps=['missing caller'],
                             response_fields=dict(resolved_evidence={'SAVE': ['test.log']}))
        self.assertEqual(result['disposition'], 'changes_required')
        self.assertEqual(result['pending'], ['copy'])
        budget = runner.Budget(self.db, runner.project_id(self.root), 'stable')
        with self.assertRaisesRegex(runner.Blocked, 'No current approval'):
            budget.check(self.root, 'implementation')
        self.proof.write_text('copy verified with caller')
        result = self.review(2, resolved=['copy'])
        self.assertEqual(result['disposition'], 'passed')
        self.assertEqual(budget.check(self.root, 'implementation')['disposition'], 'passed')
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("""UPDATE review_checks
                            SET recipe=json_set(recipe, '$.review.resolved_evidence.save', json('["missing.log"]'))
                            WHERE call_id=2""")
        with self.assertRaisesRegex(runner.Blocked, 'Historical review has an unresolved finding'):
            budget.check(self.root, 'implementation')

    def test_scoped_resolution_ignores_unsupported_items_and_raw_resolution_with_gaps(self):
        findings = [dict(id=key, severity='P2', detail=key) for key in ('save', 'copy', 'edit', 'sort')]
        self.review(0, response_fields=dict(findings=findings))
        result = self.review(1, gaps=['missing caller'], resolved=['sort'],
                             response_fields=dict(resolved_evidence={
                                 'save': ['test.log'], 'copy': [], 'edit': ['Test.log']}))
        self.assertEqual(result['disposition'], 'unverified_risk')
        self.assertEqual(result['pending'], ['copy', 'edit', 'sort'])
        self.assertEqual(self.review(2, resolved=['copy', 'edit', 'sort'])['disposition'], 'passed')

    def test_advisory_request_does_not_hide_an_unresolved_prior_blocker(self):
        self.review(0, 'permission')
        result = self.review(1, 'style', severity='P3',
                             response_fields=dict(disposition='changes_required'))
        self.assertEqual(result['disposition'], 'changes_required')
        self.assertEqual(result['pending'], ['permission'])

    def test_scoped_resolution_requires_submitted_and_cited_proof(self):
        self.review(0, 'save')
        fields = dict(resolved_evidence={'save': ['test.log']}, evidence=['test.log', 'missing.log'])
        result = self.review(1, response_fields=fields, gaps=['missing caller'])
        self.assertEqual(result['pending'], ['save'])
        self.assertEqual(result['disposition'], 'unverified_risk')

    def test_scoped_resolution_resends_unchanged_cleared_proof(self):
        self.review(0, 'save', response_fields=self.units(open_keys=['service.py']))
        result = self.review(1, gaps=['missing caller'],
                             response_fields=dict(resolved_evidence={'save': ['test.log']}))
        prompt = self.launch.call_args.args[1]
        self.assertIn('original proof', prompt)
        self.assertNotIn('neighbor data', prompt)
        self.assertEqual(result['pending'], [])
        self.assertEqual(result['disposition'], 'unverified_risk')

    def test_scoped_resolution_with_only_an_open_gap_keeps_closure_pending(self):
        self.review(0, 'save')
        fields = dict(disposition='changes_required', resolved_evidence={'save': ['test.log']})
        result = self.review(1, response_fields=fields, gaps=['missing caller'])
        self.assertEqual(result['pending'], [])
        self.assertEqual(result['disposition'], 'unverified_risk')

    def test_rotating_blockers_need_new_verification(self):
        self.review(0, 'save')
        self.review(1, 'copy', ['save'])
        with self.assertRaisesRegex(runner.Blocked, 'verification'):
            self.review(2)
        self.proof.write_text('new copy regression passed')
        self.assertEqual(self.review(2, resolved=['copy'])['disposition'], 'passed')

    def test_large_ticket_brief_and_incremental_review_use_actual_budget(self):
        ticket = self.root / 'task.md'
        ticket.write_text('Task ID: stable\n' + 'requirements\n' * 8000)
        self.neighbor.write_text('neighbor\n' * 12500)
        self.review(0, 'bug', risk='complex', task_record='task.md', response_fields=self.units(open_keys=['service.py']))
        self.assertIn('requirements', self.launch.call_args.args[1])
        self.config.write_text('[complex]\ntokens=80000')
        result = self.review(1, resolved=['bug'], risk='complex', task_record='task.md',
                             diagnosis='verified change ' * 100)
        self.assertLess(result['sentBytes'], result['fullBytes'])
        self.assertEqual(result['disposition'], 'passed')
        self.assertEqual(runner.resolve_task(self.root, 'stable', 'task.md')[0], 'stable')
        self.config.write_text('[complex]\nsnapshot_bytes=90000')
        with self.assertRaises(runner.Blocked):
            self.review(2, risk='complex', task_record='task.md')
        self.assertEqual(self.launch.call_count, 2)

    def test_long_brief_is_charged(self):
        self.launch.return_value = dict(thread='design', answer='ok')
        result = runner.execute(self.root, 'long', 'design', ['service.py'], 'review ' * 1600)
        self.assertGreater(result['budget']['estimatedTokens'], 24000 + 11000 // 3)
        self.config.write_text('[normal]\ntokens=1')
        self.launch.return_value = dict(thread='second-design', answer='ok')
        long = runner.execute(self.root, 'large', 'design', ['neighbor.txt'], 'x'*600000)
        self.assertGreater(long['budget']['chargedTokens'], 200000)

    def test_recover_confirmed_failure_keeps_cost_and_rejects_stale_input(self):
        self.launch.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.review(0)
        self.launch.side_effect = None
        for opts in ({}, dict(recover_call=1), dict(recover_call=2, diagnosis='wrong attempt')):
            with self.assertRaises(runner.Blocked):
                self.review(1, **opts)
        opts = dict(recover_call=1, diagnosis='verified process exit and corrected source')
        with self.assertRaises(runner.Blocked):
            self.review(0, **opts)
        result = self.review(1, **opts)
        self.assertGreater(result['budget']['previousTokens'], 0)
        self.assertEqual(result['disposition'], 'passed')
        with self.assertRaises(runner.Blocked):
            self.review(2, **opts)
        self.assertEqual(self.launch.call_count, 2)

    def test_recovery_keeps_unresolved_findings_and_failed_callers(self):
        (self.root/'caller.txt').write_text('caller')
        self.review(0, 'scope')
        self.launch.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.review(1, context_lines=['caller.txt:1-1'])
        self.launch.side_effect = None
        opts = dict(recover_call=2, diagnosis='corrected timeout and verified process exit')
        with self.assertRaisesRegex(runner.Blocked, 'caller'):
            self.review(2, **opts)
        self.assertEqual(self.review(2, context_lines=['caller.txt:1-1'], **opts)['pending'], ['scope'])

    def test_running_is_never_recoverable_by_diagnosis(self):
        budget = runner.Budget(self.db, runner.project_id(self.root), 'stable')
        number = budget.reserve('review', 'pending')
        with self.assertRaises(runner.Blocked):
            self.review(1, recover_call=number, diagnosis='unconfirmed exit')
        self.launch.assert_not_called()

    def test_review_regression_uses_owner_config_and_follows_changed_input(self):
        owner = self.root / 'owner'
        (owner/'.codex').mkdir(parents=True)
        cfg = owner/'.codex/workflow-budget.toml'
        def run():
            return runner.execute(self.root, 'role-regression', 'review', ['service.py'], 'review',
                                  authors=['owner'], project_root=owner, regression=True)
        cfg.write_text('[normal]\ntokens=1\ntimeout_seconds=17')
        self.launch.side_effect = lambda *a, **k: dict(thread=str(uuid4()), answer='ok')
        self.assertEqual(run()['phase'], 'review')
        self.assertEqual(self.launch.call_args.kwargs['timeout'], 17)
        self.source.write_text('version = 2')
        self.assertEqual(run()['phase'], 'recheck')
        with self.assertRaisesRegex(runner.Blocked, 'Already examined'):
            run()
        self.assertEqual(self.launch.call_count, 2)

    def test_progress_past_old_caps_and_advisory_only_pass(self):
        self.review(0, 'save', severity='P0')
        for n, old, new in [(1, 'save', 'copy'), (2, 'copy', 'edit'), (3, 'edit', 'sort')]:
            self.proof.write_text(f'verified {old}, reproduced {new}')
            r = self.review(n, new, [old], severity='P1', diagnosis=f'checked adjacent path for {new}')
            self.assertEqual(r['pending'], [new])
            self.assertEqual(r['disposition'], 'changes_required')
        self.proof.write_text('verified sorting')
        r = self.review(4, 'hint', ['sort'], severity='P3', diagnosis='verified final sort and save paths')
        self.assertEqual(r['disposition'], 'passed')
        self.assertEqual(r['budget']['totalTokens'], 5500)
        self.assertEqual(self.review(5, 'hint', severity='Suggestion')['disposition'], 'passed')
        self.assertEqual(self.review(6, 'hint', severity='Suggestion', gaps=['unverified'])['disposition'],
                         'unverified_risk')

    def test_recurrence_requires_new_diagnosis_and_real_revision(self):
        self.review(0, 'save')
        self.review(1, 'copy', ['save'])
        self.proof.write_text('verified copy')
        self.review(2, 'SAVE', ['copy'])
        with self.assertRaisesRegex(runner.Blocked, 'recurred'):
            self.review(3)
        with self.assertRaisesRegex(runner.Blocked, 'Already examined'):
            self.review(2, diagnosis='stale cache fixed')
        self.assertEqual(self.launch.call_count, 3)
        self.assertEqual(self.review(3, resolved=['save'], diagnosis='stale cache fixed')['disposition'], 'passed')

    def test_silent_omission_and_repeated_findings_cannot_pass(self):
        self.review(0, 'same')
        self.assertEqual(self.review(1)['disposition'], 'changes_required')
        with self.assertRaisesRegex(runner.Blocked, 'No blocking'):
            self.review(2)
        self.review(2, 'same', diagnosis='route ignores id')
        with self.assertRaisesRegex(runner.Blocked, 'No blocking'):
            self.review(3, diagnosis='route ignores id')
        self.assertEqual(self.launch.call_count, 3)

    def test_legacy_clearance_cannot_omit_material_after_caller_edit(self):
        caller = self.root/'caller.txt'
        caller.write_text('read')
        self.review(0, context_lines=['caller.txt:1-1'])
        caller.write_text('write')
        self.assertEqual(self.review(1, context_lines=['caller.txt:1-1'])['reused'], [])
        self.assertIn('neighbor data', self.launch.call_args.args[1])

    def test_open_retained_key_blocks_immediate_local_approval(self):
        self.review(0, response_fields={'verified_units': self.units()['verified_units']})
        result = self.review(1, response_fields={'open_keys': ['neighbor.txt']})
        self.assertIn('neighbor.txt', result['reused'])
        budget = runner.Budget(self.db, runner.project_id(self.root), 'stable')
        with self.assertRaises(runner.Blocked):
            budget.check(self.root, 'implementation')
        self.assertEqual(result['disposition'], 'unverified_risk')
        self.assertEqual(self.review(2)['reused'], [])

    def test_incremental_prompt_retains_findings_and_rechecks_all_inputs_at_closure(self):
        self.proof.write_text('updated proof')
        self.review(0, 'save', response_fields=self.units(open_keys=['service.py']))
        r = self.review(1, resolved=['save'])
        prompt = self.launch.call_args.args[1]
        self.assertNotIn('neighbor data', prompt)
        self.assertIn('trigger at revision 0', prompt)
        self.assertIn('updated proof', prompt)
        self.assertLess(r['sentBytes'], r['fullBytes'])
        budget = runner.Budget(self.db, runner.project_id(self.root), 'stable')
        self.assertEqual(budget.check(self.root, 'implementation')['disposition'], 'passed')
        self.neighbor.write_text('changed upstream')
        with self.assertRaisesRegex(runner.Blocked, 'stale'):
            budget.check(self.root, 'implementation')
        self.review(2)
        self.assertIn('changed upstream', self.launch.call_args.args[1])
        self.assertIn('updated proof', self.launch.call_args.args[1])
        self.review(3, include=['neighbor.txt', 'test.log'])
        self.assertIn('updated proof', self.launch.call_args.args[1])
        self.assertIn('changed upstream', self.launch.call_args.args[1])

    def units(self, dependencies=(), **extra):
        return dict(verified_units={'A1': dict(files=['neighbor.txt'], dependencies=list(dependencies),
                                              evidence=['test.log'])}, **extra)

    def test_unrelated_gap_can_reuse_independently_verified_unit_through_closure(self):
        self.review(0, 'save', gaps=['missing permission'], response_fields=self.units(open_keys=['service.py']))
        second = self.review(1, gaps=['need result'], response_fields=dict(
            open_keys=['service.py'], resolved_evidence={'save': ['test.log']}))
        self.assertEqual(second['reused'], ['neighbor.txt'])
        self.assertIn('original proof', self.launch.call_args.args[1])
        self.assertNotIn('neighbor data', self.launch.call_args.args[1])
        self.assertNotEqual(second['disposition'], 'passed')
        final = self.review(2)
        self.assertEqual(final['reused'], ['neighbor.txt'])
        self.assertLess(final['sentBytes'], final['fullBytes'])
        budget = runner.Budget(self.db, runner.project_id(self.root), 'stable')
        self.assertEqual(budget.check(self.root, 'implementation')['disposition'], 'passed')
        self.assertEqual(self.launch.call_count, 3)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE review_checks SET recipe=json_remove(recipe,'$.review.verified_units') WHERE call_id=1")
        with self.assertRaisesRegex(runner.Blocked, 'reuse'):
            budget.check(self.root, 'implementation')

    def test_full_recheck_can_replace_unverifiable_legacy_omission(self):
        self.review(0, response_fields=self.units())
        self.assertEqual(self.review(1)['reused'], ['neighbor.txt'])
        # The old reviewer named the file but never bound its dependencies.
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE review_checks SET recipe=json_remove(recipe,'$.review.verified_units') WHERE call_id=1")
            db.execute("UPDATE review_checks SET recipe=json_set(recipe,'$.retained',json('{}')) WHERE call_id=2")
        budget = runner.Budget(self.db, runner.project_id(self.root), 'stable')
        with self.assertRaisesRegex(runner.Blocked, 'reuse'):
            budget.check(self.root, 'implementation')
        with self.assertRaisesRegex(runner.Blocked, 'reuse'):
            self.review(2)
        self.assertEqual(self.review(2, risk='critical')['reused'], [])
        self.assertIn('neighbor data', self.launch.call_args.args[1])
        self.assertEqual(budget.check(self.root, 'implementation')['disposition'], 'passed')
        self.assertEqual(self.launch.call_count, 3)

    def test_unit_needs_valid_keys_and_unchanged_dependencies(self):
        self.review(0, gaps=['need result'], response_fields=self.units(['missing.txt'], open_keys=['service.py']))
        self.assertEqual(self.review(1, response_fields=self.units(['service.py']))['reused'], [])
        self.assertEqual(self.review(2, response_fields=self.units())['reused'], [])
        self.proof.write_text('new verification')
        self.assertEqual(self.review(3, response_fields=self.units())['reused'], [])
        self.assertEqual(self.review(4, include=['neighbor.txt'], response_fields=self.units())['reused'], [])
        self.assertEqual(self.review(5, risk='critical')['reused'], [])

    def test_affected_or_unscoped_gap_cannot_authorize_reuse(self):
        fields = self.units()
        fields['open_keys'] = ['neighbor.txt']
        self.review(0, gaps=['need permission'], response_fields=fields)
        fields.pop('open_keys')
        self.assertEqual(self.review(1, gaps=['need coverage'], response_fields=fields)['reused'], [])
        self.assertEqual(self.review(2)['reused'], [])

    def test_caller_change_invalidates_unit_even_when_reviewed_file_is_unchanged(self):
        caller = self.root/'caller.txt'
        caller.write_text('dispatch v1')
        fields = self.units(['caller.txt#L1-L1'])
        opts = dict(context_lines=['caller.txt:1-1'], response_fields=fields)
        self.review(0, **opts)
        self.assertIn('neighbor.txt', self.review(1, **opts)['reused'])
        caller.write_text('dispatch v2')
        self.assertEqual(self.review(2, **opts)['reused'], [])

    def test_verified_excerpts_follow_source_dependencies(self):
        caller = self.root / 'caller.txt'
        caller.write_text('first')
        fields = self.units()
        fields['verified_units']['A1']['files'].append('caller.txt#L1-L1')
        opts = dict(context_lines=['caller.txt:1-1'], response_fields=fields)
        self.review(0, **opts)
        self.assertEqual(self.review(1, **opts)['reused'], ['neighbor.txt'])
        caller.write_text('second')
        self.assertEqual(self.review(2, **opts)['reused'], [])

    def test_only_test_additions_allow_selective_reuse(self):
        from review_gate import reusable
        self.review(0, response_fields=self.units())
        with closing(sqlite3.connect(self.db)) as db:
            old = json.loads(db.execute('SELECT recipe FROM review_checks').fetchone()[0])
        old['scope'] = dict(head='abc', baseline='abc', modes={'neighbor.txt':'100644'}, changed=['neighbor.txt'])
        for name, expected in [('tests/test_extra.py', ['neighbor.txt']), ('config.py', []), ('tests/conftest.py', [])]:
            scope = dict(old['scope'], modes={'neighbor.txt':'100644',name:'100644'}, changed=['neighbor.txt',name])
            current = dict(old, hashes={**old['hashes'],name:'new'}, scope=scope, excluded=[])
            self.assertEqual(reusable(old, current, [])[1], expected)
            scope['head'] = 'different'
            self.assertEqual(reusable(old, current, [])[1], [])

    def test_shared_configuration_change_reopens_all_units(self):
        config = self.root/'shared.toml'
        config.write_text('enabled = true')
        opts = dict(context_lines=['shared.toml:1-1'], response_fields=self.units())
        self.review(0, **opts)
        config.write_text('enabled = false')
        self.assertEqual(self.review(1, **opts)['reused'], [])

    def test_open_dependency_invalidates_linked_units_transitively(self):
        consumer = self.root/'view.txt'
        consumer.write_text('read through neighbor')
        fields = self.units(['service.py'], open_keys=['service.py'])
        fields['verified_units']['A2'] = dict(files=['view.txt'], dependencies=['neighbor.txt'], evidence=['test.log'])
        for n in range(2):
            self.source.write_text(f'version = {n}')
            self.launch.return_value = dict(thread=str(uuid4()), answer=json.dumps(dict(
                disposition='unverified_risk', findings=[], gaps=['missing test'], evidence=['test.log'],
                coverage=dict(business='save', regression='read', tests='render'), **fields)))
            result = runner.execute(self.root, 'stable', 'recheck' if n else 'review',
                                    ['service.py', 'neighbor.txt', 'view.txt'], 'review',
                                    authors=['author'], evidence=['test.log'])
        self.assertEqual(result['reused'], [])

    def test_new_gap_revokes_previously_retained_unit(self):
        self.review(0, response_fields=self.units())
        result = self.review(1, gaps=['missing readback'], response_fields={'open_keys': ['neighbor.txt']})
        self.assertIn('neighbor.txt', result['reused'])
        self.assertNotIn('neighbor.txt', self.review(2)['reused'])
        self.assertIn('neighbor data', self.launch.call_args.args[1])

    def test_disjoint_blocker_churn_needs_diagnosis_despite_fresh_logs(self):
        self.review(0, 'save')
        for version, old, new in [(1, 'save', 'sort'), (2, 'sort', 'copy')]:
            self.proof.write_text('verified ' + old)
            self.review(version, new, [old])
        self.proof.write_text('copy verified')
        with self.assertRaisesRegex(runner.Blocked, 'converg'):
            self.review(3, resolved=['copy'])
        self.assertEqual(self.launch.call_count, 3)
        result = self.review(3, resolved=['copy'], diagnosis='fixed shared boundary with all three paths covered')
        self.assertEqual(result['disposition'], 'passed')

    def test_unknown_severity_and_contradictory_resolution_fail_closed(self):
        self.assertEqual(self.review(0, 'save', severity='p9')['disposition'], 'invalid_response')
        self.assertEqual(self.review(1, 'save', ['save'])['disposition'], 'invalid_response')
        with self.assertRaisesRegex(runner.Blocked, 'Repeated invalid'):
            self.review(2)
        self.assertEqual(self.launch.call_count, 2)

    def test_policy_precedence_timeout_and_unknown_setting(self):
        self.config.write_text('[normal]\ntokens=80000\ntimeout_seconds=21')
        project = self.root / '.codex'
        project.mkdir()
        (project / self.config.name).write_text('[normal]\ntokens=70000\ntimeout_seconds=14')
        override = self.root / 'task.toml'
        override.write_text('[normal]\ntimeout_seconds=9')
        self.assertEqual(policy(self.root, self.home)['timeout_seconds'], 14)
        result = self.review(0, budget_config=override)
        self.assertIsNone(result['budget']['availableTokens'])
        self.assertEqual(self.launch.call_args.kwargs['timeout'], 9)
        for setting in ['timeout_seconds=true', 'timeout_seconds=0', 'max_calls=2', 'snapshot_bytes=-1']:
            override.write_text('[normal]\n' + setting)
            with self.assertRaises(runner.Blocked):
                self.review(1, budget_config=override)
        self.assertEqual(self.launch.call_count, 1)

    def test_old_quotas_do_not_limit_design_review_or_recheck(self):
        self.config.write_text('[defaults]\ntokens=1\nseconds=1\nimplementation_percent=99\nwarning_percent=1')
        project = self.root / '.codex'
        project.mkdir()
        (project / self.config.name).write_text('[complex]\ntokens=1\nseconds=1')
        override = self.root / 'task.toml'
        override.write_text('[complex]\ntokens=1\nseconds=1\ntimeout_seconds=19')
        self.launch.return_value = dict(thread='design', answer='plan')
        opts = dict(risk='complex', budget_config=override)
        runner.execute(self.root, 'stable', 'design', ['service.py'], 'design', **opts)
        self.review(0, **opts)
        result = self.review(1, **opts)
        self.assertEqual([call.kwargs['timeout'] for call in self.launch.call_args_list], [19]*3)
        self.assertEqual(self.launch.call_args.args[3], 'high')
        self.assertFalse(result['budget']['warning'])
        self.assertFalse(result['budget']['exhausted'])
        self.assertGreater(result['budget']['totalTokens'], 1)
        self.assertIsNone(result['budget']['availableTokens'])
        self.assertIsNone(result['budget']['availableSeconds'])

    def test_legacy_sol_and_astra_share_one_budget_across_model_changes(self):
        self.review(0)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute('DELETE FROM review_usage')
        self.config.write_text('[defaults]\nastra_tokens=1\nastra_seconds=1\n[normal]\ntokens=90000\nwarning_percent=70')
        self.assertNotIn('astra_tokens', policy(self.root, self.home))
        role = dict(model='gpt-6.3-astra', reasoning_effort='high', instructions='review')
        read = Path.read_text
        def settings(path, *args, **kwargs):
            if path.name == 'roles.json':
                return json.dumps({'roles': {'reviewer': role}})
            return read(path, *args, **kwargs)
        with patch.object(Path, 'read_text', settings):
            for version in range(1, 5):
                r = self.review(version)
                self.assertEqual(r['budget']['previousEstimates'], 1)
                self.assertEqual(r['budget']['totalTokens'], 60000 + version * 1100)
                self.assertEqual(self.launch.call_args.args[2], role['model'])
        with self.assertRaisesRegex(runner.Blocked, 'Already examined'):
            self.review(4)
        self.assertFalse(self.review(5)['budget']['warning'])
        self.assertEqual(self.review(6, include=['neighbor.txt'])['budget']['totalTokens'], 66600)
        self.assertEqual(self.launch.call_count, 7)

    def test_removing_evidence_is_not_progress_on_a_gap(self):
        (self.root / 'caller.txt').write_text('old context')
        self.review(0, gaps=['missing test'], context_lines=['caller.txt:1-1'])
        with self.assertRaisesRegex(runner.Blocked, 'previously examined'):
            runner.execute(self.root, 'stable', 'recheck', ['service.py', 'neighbor.txt'],
                           'Review again', authors=['author'], evidence=['test.log'])
        self.launch.assert_called_once()

    def test_reordered_gaps_require_diagnosis(self):
        self.review(0, gaps=['missing caller', 'missing result'])
        self.review(1, gaps=['missing result', 'missing caller'])
        with self.assertRaisesRegex(runner.Blocked, 'gap'):
            self.review(2)
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(self.review(2, diagnosis='added caller and log')['disposition'], 'passed')

    def test_gap_returning_after_intermediate_revision_stops(self):
        self.review(0, gaps=['missing caller'])
        self.review(1, gaps=['missing result'])
        self.review(2, gaps=['Missing caller'])
        with self.assertRaisesRegex(runner.Blocked, 'gap'):
            self.review(3)
        self.assertEqual(self.launch.call_count, 3)

    def test_upgrade_recovers_string_absent_from_saved_pending(self):
        self.review(0, 'old')
        with closing(sqlite3.connect(self.db)) as conn, conn:
            recipe = json.loads(conn.execute('SELECT recipe FROM review_checks').fetchone()[0])
            recipe['review'].update(findings=['permissions.py allows guests'], pending={})
            recipe['review'].pop('resolved', None)
            conn.execute('UPDATE review_checks SET recipe=?', (json.dumps(recipe),))
        r = self.review(1)
        self.assertEqual(r['disposition'], 'changes_required')
        self.assertEqual(len(r['pending']), 1)
        self.assertIn(r['pending'][0], self.launch.call_args.args[1])
        r = self.review(2, resolved=r['pending'], diagnosis='guest check restored')
        self.assertEqual(r['disposition'], 'passed')
        self.assertEqual(self.review(3)['disposition'], 'passed')

    def test_unproven_resolution_does_not_clear_an_issue(self):
        self.review(0, 'permission')
        unsupported = dict(disposition='passed', resolved=['permission'], findings=[], gaps=[],
                           coverage=dict(business='guest', regression='access', tests='deny'),
                           evidence=['invented.log'])
        self.launch.return_value = dict(thread=str(uuid4()), answer=json.dumps(unsupported))
        self.source.write_text('version = 1')
        r = runner.execute(self.root, 'stable', 'recheck', ['service.py', 'neighbor.txt'],
                           'Review again', authors=['author'], evidence=['test.log'])
        self.assertEqual(r['disposition'], 'insufficient_evidence')
        self.assertEqual(r['pending'], ['permission'])
        r = self.review(2, diagnosis='verify against real access log')
        self.assertEqual(r['disposition'], 'changes_required')
        with self.assertRaisesRegex(runner.Blocked, 'No current approval'):
            runner.Budget(self.db, runner.project_id(self.root), 'stable').check(self.root, 'implementation')

    def test_omitted_caller_blocks_even_on_new_source(self):
        caller = self.root / 'caller.txt'
        caller.write_text('renderTasks')
        self.review(0, context_lines=['caller.txt:1-1'])
        caller.write_text('bypass')
        with self.assertRaisesRegex(runner.Blocked, 'caller'):
            self.review(1)
        self.launch.assert_called_once()
        self.review(1, context_lines=['caller.txt:1-1'])
        self.assertIn('bypass', self.launch.call_args.args[1])

    def test_damaged_historical_resolution_cannot_clear_blocker(self):
        self.review(0, 'permission')
        self.review(1, gaps=['unverified claim'])
        with closing(sqlite3.connect(self.db)) as conn, conn:
            recipe = json.loads(conn.execute('SELECT recipe FROM review_checks WHERE call_id=2').fetchone()[0])
            recipe['review'].update(resolved=['permission'], pending={}, disposition='insufficient_evidence', gaps=[])
            conn.execute('UPDATE review_checks SET recipe=? WHERE call_id=2', (json.dumps(recipe),))
        r = self.review(2, diagnosis='verified the missing permission evidence')
        self.assertEqual(r['pending'], ['permission'])

    def test_shrinking_gaps_still_require_diagnosis(self):
        self.review(0, gaps=['missing caller', 'page', 'edit'])
        self.review(1, gaps=['missing caller', 'copy'])
        with self.assertRaisesRegex(runner.Blocked, 'gap'):
            self.review(2)
        self.assertEqual(self.launch.call_count, 2)

    def test_persistent_gap_amid_churn_stops_dispatch(self):
        self.review(0, gaps=['missing caller', 'missing page two'])
        self.review(1, gaps=['missing caller', 'missing edit'])
        with self.assertRaisesRegex(runner.Blocked, 'gap'):
            self.review(2, gaps=['missing caller', 'missing copy'])
        self.assertEqual(self.launch.call_count, 2)

    def test_new_design_allowed_but_formatting_never_reopens(self):
        def design():
            return runner.execute(self.root, 'design', 'design', ['service.py'], 'Check design')
        self.launch.side_effect = lambda *args, **kw: dict(thread=str(uuid4()), answer='advice')
        design()
        self.source.write_text('version=0')
        with self.assertRaisesRegex(runner.Blocked, 'unchanged'):
            design()
        self.source.write_text('version=1')
        self.assertTrue(design()['budget']['estimated'])
        self.assertEqual(self.launch.call_count, 2)
