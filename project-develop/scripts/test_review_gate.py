"""Review closure against real temporary Git trees and controlled CLI responses."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import architect_run as runner
from review_gate import disposition


def reply(**changes):
    answer = dict(disposition='passed', findings=[], gaps=[], evidence=['.scratch/checks.log#L2-L2'],
                  coverage=dict(business='personal template first save read back as PERSONAL',
                                regression='Company keeps sorting after switching from All',
                                tests='eleven templates with ten rows per page reveal unpaged rendering'))
    return json.dumps({**answer, **changes})


class ReviewGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / '.scratch'
        self.home.mkdir()
        self.client = self.root / 'client.py'
        self.client.write_text('page_size = 20\n')
        (self.root / '.gitignore').write_text('.scratch/\n')
        self.log = self.home / 'checks.log'
        self.log.write_text('private\nCompany: 10 + 1, passed\n')
        self.git('init', '-q')
        self.git('add', '.')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'baseline')
        self.client.write_text('page_size = 10\n')
        self.enterContext(patch.object(runner, 'home', return_value=self.home))
        self.response = reply()
        self.launch = self.enterContext(patch.object(runner, 'launch_cli', side_effect=lambda *_, **kw:
            dict(thread=str(uuid4()), answer=self.response)))
        self.budget = runner.Budget(self.home / 'workflow-architect.sqlite', runner.project_id(self.root), 'scope')

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.root), *args], check=True, capture_output=True, timeout=10)

    def review(self, phase='review', files=(), diffs=('client.py',), **options):
        return runner.execute(self.root, 'scope', phase, files, 'Check the customer contract',
                              authors=['owner'], diffs=diffs,
                              evidence_lines=options.pop('evidence_lines', ['.scratch/checks.log:2-2']), **options)

    def check(self, passed):
        result = subprocess.run([sys.executable, '-B', runner.__file__, '--task', 'scope', '--phase', 'check'],
                                cwd=self.root, env=dict(os.environ, CODEX_HOME=str(self.home)), capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0 if passed else 1, (result.stdout, result.stderr))
        if passed:
            self.assertEqual(json.loads(result.stdout)['disposition'], 'passed')
        else:
            self.assertIn('pending', result.stderr)

    def reviewed_fix(self, severity='P2', risk='normal', **extra):
        fields = dict(disposition='changes_required',
                      findings=[dict(id='page', severity=severity, detail='off by one')],
                      local_fixes={'page': ['client.py']}, open_keys=['client.py'])
        self.response = reply(**{**fields, **extra})
        result = self.review(risk=risk)
        self.assertEqual(result['disposition'], 'changes_required')
        self.client.write_text('page_size = 11\n')
        log = self.home / 'page.log'
        log.write_text('11 items, 1 page, OK\n')
        return dict(reservation=result['reservation'], risk='low',
                    files={'client.py': hashlib.sha256(self.client.read_bytes()).hexdigest()},
                    checks={'page': dict(status='passed', command='python test_pages.py', exitCode=0, observed='11 on one page',
                                         log='.scratch/page.log', sha256=hashlib.sha256(log.read_bytes()).hexdigest())})

    def regression_command(self):
        (self.home / 'test_pages.py').write_text(
            'import unittest\nfrom client import page_size\nclass Pages(unittest.TestCase):\n'
            '    def test_count(self): self.assertEqual(page_size, 11)\n')
        return [sys.executable, '-B', '-m', 'unittest', 'discover', '-s', '.scratch', '-p', 'test_pages.py']

    def run_fix(self):
        return self.budget.verify(self.root, '.scratch/fix.json', self.regression_command())

    def close_fix(self, record):
        path = self.home / 'fix.json'
        path.write_text(json.dumps(record))
        return self.budget.check(self.root, 'implementation', closure='.scratch/fix.json')

    def test_local_cli_closes_scoped_p2_without_second_model_or_overwriting_review(self):
        record = self.reviewed_fix()
        self.check(False)
        def call(*args):
            return subprocess.run([sys.executable, '-B', runner.__file__, '--task', 'scope', '--phase', *args],
                                  cwd=self.root, env=dict(os.environ, CODEX_HOME=str(self.home)),
                                  capture_output=True, text=True, timeout=20)
        result = call('verify', '--evidence', '.scratch/fix.json', '--run', *self.regression_command())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['disposition'], 'locally_verified')
        self.git('add', 'client.py')
        self.assertEqual(json.loads(call('status').stdout)['developmentSave'], 'locally_verified')
        checked = call('check')
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertEqual(json.loads(checked.stdout), json.loads(result.stdout))
        self.assertEqual(self.launch.call_count, 1)
        with closing(sqlite3.connect(self.budget.db)) as db:
            self.assertEqual(db.execute('SELECT verdict FROM review_checks').fetchall(), [('changes_required',)])
            self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0], 1)
        (self.home / 'fix.json.log').write_text('changed')
        self.check(False)

    def test_local_rejects_wrong_scope_incomplete_or_stale_proof(self):
        record = self.reviewed_fix()
        check = record['checks']['page']
        for bad in (dict(risk='high'), dict(reservation=999), dict(files={'client.py': 'old'}),
                    dict(checks={}), dict(checks={'page': dict(check, exitCode=1)}),
                    dict(checks={'page': dict(check, sha256='bad')}),
                    dict(checks={'page': dict(check, status='failed')}),
                    dict(checks={'page': dict(check, log='../outside')})):
            with self.subTest(bad=bad), self.assertRaises((runner.Blocked, ValueError)):
                self.close_fix({**record, **bad})
        self.budget.verify(self.root, '.scratch/real.json', self.regression_command())
        self.client.write_text('page_size = 12\n')
        with self.assertRaises(runner.Blocked):
            self.budget.check(self.root, 'implementation')

    def test_local_closure_stops_on_additional_open_keys(self):
        with self.assertRaises(runner.Blocked):
            self.close_fix(self.reviewed_fix(open_keys=['client.py', 'another.py']))

    def test_local_closure_detects_rewritten_report(self):
        record = self.reviewed_fix()
        self.run_fix()
        record = json.loads((self.home / 'fix.json').read_text())
        record['checks']['page']['observed'] = 'different result'
        (self.home / 'fix.json').write_text(json.dumps(record))
        with self.assertRaisesRegex(runner.Blocked, 'record changed'):
            self.budget.check(self.root, 'implementation')

    def test_local_closure_stops_on_unreviewed_neighbor(self):
        record = self.reviewed_fix()
        (self.root / 'other.py').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'Unreviewed'):
            self.close_fix(record)

    def test_local_closure_does_not_survive_new_independent_review(self):
        record = self.reviewed_fix()
        self.run_fix()
        self.client.write_text('page_size = 17\n')
        self.response = reply(disposition='changes_required', findings=[dict(id='page', severity='P1', detail='regression')])
        self.review('recheck')
        self.check(False)

    def test_local_closure_cannot_clear_critical_review(self):
        with self.assertRaises(runner.Blocked):
            self.close_fix(self.reviewed_fix(risk='critical'))

    def test_local_closure_cannot_clear_severe_issue(self):
        with self.assertRaises(runner.Blocked):
            self.close_fix(self.reviewed_fix(severity='P1'))

    def test_local_closure_requires_scoped_independent_permission(self):
        with self.assertRaises(runner.Blocked):
            self.close_fix(self.reviewed_fix(local_fixes={}))

    def test_local_closure_cannot_clear_unknown_gaps(self):
        with self.assertRaises(runner.Blocked):
            self.close_fix(self.reviewed_fix(gaps=['authorization behavior not tested']))

    def test_false_pass_and_handwritten_receipts_cannot_close(self):
        record = self.reviewed_fix()
        log = self.home / 'page.log'
        log.write_text('Ran 2 tests in 0.02s\n\nFAILED (failures=2)\n')
        record['checks']['page']['sha256'] = hashlib.sha256(log.read_bytes()).hexdigest()
        with self.assertRaises(runner.Blocked):
            self.close_fix(record)
        log.write_text('Ran 2 tests in 0.02s\n\nOK\n')
        record['checks']['page']['sha256'] = hashlib.sha256(log.read_bytes()).hexdigest()
        with self.assertRaises(runner.Blocked):
            self.close_fix(record)
        self.check(False)

    def test_capture_rejects_false_success_and_invalidates_old_result(self):
        self.reviewed_fix()
        self.run_fix()
        for output in ('Ran 2 tests in 0.02s\n\nFAILED (failures=2)', 'Ran 0 tests in 0.0s\n\nOK',
                       'not a test report', 'Ran 2 tests in 0.02s\n\nOK (skipped=2)'):
            with self.assertRaises(runner.Blocked):
                self.budget.verify(self.root, f'.scratch/{uuid4()}.json', [sys.executable, '-c', f'print({output!r})'])
            self.check(False)
        command = self.regression_command()
        (self.home / 'test_pages.py').write_text('import unittest\nclass Pages(unittest.TestCase):\n'
                                                 '    def test_bad(self): self.fail()\n')
        with self.assertRaisesRegex(runner.Blocked, 'Tests exited'):
            self.budget.verify(self.root, '.scratch/failed.json', command)
        self.assertEqual(self.budget.status(self.root)['next'], 'diagnose')
        self.check(False)
        self.client.write_text('page_size = 14\n')
        self.assertEqual(self.budget.status(self.root)['next'], 'verify-local')

    def test_local_status_and_repeat_review_share_final_snapshot(self):
        self.reviewed_fix()
        self.client.write_text('page_size = 10\n')
        self.assertEqual(self.budget.status(self.root)['next'], 'fix')
        self.client.write_text('page_size = 11\n')
        self.assertEqual(self.budget.status(self.root)['next'], 'verify-local')
        self.run_fix()
        self.assertEqual(self.budget.status(self.root)['next'], 'ready')
        with self.assertRaisesRegex(runner.Blocked, 'locally verified'):
            self.review('recheck')
        self.assertEqual(self.launch.call_count, 1)
        self.client.write_text('page_size = 18\n')
        self.assertNotEqual(self.budget.status(self.root)['next'], 'ready')

    def test_plan_selects_changed_function_and_call_sites_offline(self):
        from review_material import suggest
        self.client.write_text('def page(n):\n    return n // 10\n\ndef unrelated(): return 0\n')
        (self.root/'user.py').write_text('from client import page\nn = page(23)\n')
        (self.root/'noise.py').write_text('from other import page\npage(1)\n')
        (self.root/'test_user.py').write_text('from client import page\nassert page(10) == 1\n')
        self.git('add', '.')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'page')
        self.client.write_text(self.client.read_text().replace('n //', '(n + 9) //'))
        (self.root/'unknown.md').write_text('context')
        self.log.write_text('private\nRan 1 test in 0.1s\n\nOK\n')
        result = suggest(self.root, ['.scratch/checks.log'])
        self.assertEqual(result['evidence'], ['.scratch/checks.log:2-2', '.scratch/checks.log:4-4'])
        self.assertEqual(result['functions'], {'client.py': ['page']})
        self.assertEqual(result['diff'], ['client.py'])
        self.assertEqual(result['file'], ['unknown.md'])
        self.assertEqual(result['callers'], ['user.py:2-2'])
        self.assertEqual(result['tests'], ['test_user.py:2-2'])
        self.assertEqual(result['inspect'], ['unknown.md'])
        self.assertFalse(self.budget.db.exists())

    def test_status_distinguishes_pause_and_low_risk_without_charging(self):
        self.assertEqual(self.budget.status(self.root, paused=True)['next'], 'pending')
        self.assertEqual(self.budget.status(self.root, minor=True)['next'], 'lead-verify')
        self.assertFalse(self.budget.db.exists())
        self.reviewed_fix(severity='P1')
        ledger = self.home/'usage.json'
        ledger.write_text(json.dumps([dict(stage='build', model='local', tokens=90, estimated=False),
                                      dict(stage='tester', model='local', tokens=22, estimated=True)]))
        state = self.budget.status(self.root, minor=True, paused=True, usage_file=ledger)
        self.assertEqual(state['next'], 'pending')
        self.assertEqual(state['usage']['cli/build/local']['measuredTokens'], 90)
        self.assertEqual(state['usage']['cli/tester/local']['estimatedTokens'], 22)
        self.assertEqual(self.launch.call_count, 1)

    def test_development_save_does_not_reopen_or_approve_review(self):
        def status(*options):
            run = subprocess.run([sys.executable, '-B', runner.__file__, '--task', 'scope',
                                  '--phase', 'status', *options], cwd=self.root,
                                 env=dict(os.environ, CODEX_HOME=str(self.home)),
                                 capture_output=True, text=True, check=True, timeout=15)
            return json.loads(run.stdout)

        self.assertEqual(status('--minor')['developmentSave'], 'lead-verify')
        self.assertEqual(status('--paused')['developmentSave'], 'verify-and-record-pending')
        self.assertFalse(self.budget.db.exists())
        self.reviewed_fix(severity='P1')
        before = self.budget.db.read_bytes()
        for options in [(), ('--paused',)]:
            state = status(*options)
            self.assertEqual(state['next'], 'pending' if options else 'recheck')
            self.assertEqual(state['developmentSave'], 'verify-and-record-pending')
            self.assertNotIn('approval', state)
        self.check(False)
        self.assertEqual(self.budget.db.read_bytes(), before)
        self.assertEqual(self.launch.call_count, 1)

    def test_preview_with_history_does_not_mutate_the_ledger(self):
        self.reviewed_fix(severity='P1')
        before = self.budget.db.read_bytes()
        result = self.review('recheck', preview=True)
        self.assertGreater(result['sentBytes'], 0)
        self.assertGreater(result['headerBytes'], 0)
        self.assertEqual(self.budget.db.read_bytes(), before)
        self.assertEqual(self.launch.call_count, 1)

    def test_supported_suites_require_consistent_success(self):
        from workflow_checks import test_counts
        node = '# tests 2\n# pass 2\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n'
        for text in [node, '2 passed in 0.1s', 'Ran 2 tests in 0.1s\n\nOK\n']:
            self.assertEqual(test_counts(text)['passed'], 2)
        for text in [node + '# fail 0\n', '1 failed\n2 passed in 0.01s', 'Ran 0 tests in 0.1s\nOK',
                     '1 passed, 1 skipped in 0.5s', 'Ran 1 test in 0s\nFAILED (failures=1)']:
            with self.subTest(text=text), self.assertRaises(runner.Blocked):
                test_counts(text)

    def test_verify_rejects_print_only_success(self):
        self.reviewed_fix()
        with self.assertRaises(runner.Blocked):
            self.budget.verify(self.root, '.scratch/fake.json',
                               [sys.executable, '-c', 'print("Ran 1 test in 0.01s\\nOK")'])

    def test_preview_never_reserves_or_launches(self):
        options = dict(authors=['owner'], diffs=['client.py'], evidence_lines=['.scratch/checks.log:2-2'])
        preview = runner.execute(self.root, 'scope', 'review', [], 'preview', preview=True, **options)
        self.assertGreater(preview['estimatedTokens'], 0)
        self.assertEqual(preview['phase'], 'review')
        self.assertFalse(self.budget.db.exists())
        self.assertEqual(self.launch.call_count, 0)

    def test_contradictory_and_incomplete_responses_never_pass(self):
        for value, expected in [
            ('approved', 'invalid_response'), ('[]', 'invalid_response'),
            ('{"disposition":"failed","disposition":"passed"}', 'invalid_response'),
            (reply(findings=['wrong save route']), 'changes_required'),
            (reply(gaps=['navigation race']), 'unverified_risk'),
            (reply(coverage={'tests': 'green'}), 'insufficient_evidence'),
            (reply(evidence=['invented']), 'insufficient_evidence'),
            (reply(disposition='unknown'), 'invalid_response'),
            (reply(disposition='changes_required'), 'changes_required'),
        ]:
            with self.subTest(value=value):
                self.assertEqual(disposition(value, ['.scratch/checks.log#L2-L2'], 'implementation'), expected)

    def test_advisory_only_request_still_requires_complete_review(self):
        suggestion = dict(id='optional', severity='Suggestion', detail='name preference')
        for changes, expected in [
            ({}, 'passed'),
            (dict(gaps=['missing test']), 'unverified_risk'),
            (dict(coverage={'tests': 'green'}), 'insufficient_evidence'),
            (dict(evidence=['unsubmitted.log']), 'insufficient_evidence'),
        ]:
            with self.subTest(changes=changes):
                answer = reply(disposition='changes_required', findings=[suggestion], **changes)
                self.assertEqual(disposition(answer, ['.scratch/checks.log#L2-L2'], 'implementation'), expected)

    def test_real_cli_missing_proof_never_reserves(self):
        result = subprocess.run([sys.executable, '-B', runner.__file__, '--task', 'scope', '--phase', 'review',
                                 '--author', 'owner', '--diff', 'client.py', '--context-lines', 'client.py:1-1'],
                                cwd=self.root, env=dict(os.environ, CODEX_HOME=str(self.home)), input='review', text=True, capture_output=True, timeout=15)
        self.assertIn('original verification results', result.stderr)
        self.assertFalse(self.budget.db.exists())
        self.check(False)

    def test_final_check_is_local_and_reopens_after_evidence_or_source_change(self):
        self.review(context_lines=['client.py:1-1'])
        prompt = self.launch.call_args.args[1]
        self.assertIn('client.py#L1-L1', prompt)
        self.assertIn('+page_size = 10', prompt)
        self.assertNotIn('private', prompt)
        self.check(True)
        self.git('add', 'client.py')
        self.check(True)
        self.log.write_text('private\nCompany: FAILED\n')
        self.check(False)
        self.log.write_text('private\nCompany: 10 + 1, passed\n')
        self.client.write_text('page_size = 100\n')
        self.check(False)
        self.assertEqual(self.launch.call_count, 1)

    def test_reviewed_patch_cannot_hide_unsubmitted_source_or_unrelated_staging(self):
        (self.home / 'old.patch').write_text('stale diff')
        with self.assertRaisesRegex(ValueError, 'Unreviewed Git paths'):
            self.review(files=['.scratch/old.patch'], diffs=[])
        self.launch.assert_not_called()
        local = self.root / 'local.config'
        local.write_text('not for review')
        self.review(excluded=['local.config'])
        self.assertNotIn('not for review', self.launch.call_args.args[1])
        self.check(True)
        self.git('add', 'local.config')
        self.check(False)

    def test_followup_addition_and_merge_invalidate_old_approval(self):
        self.review()
        (self.root / 'copy.py').write_text('copy_source = "Group"\n')
        self.check(False)
        self.response = reply(findings=['copy inherits Group'])
        old = self.review('recheck', files=['copy.py'])
        self.check(False)
        (self.root / 'copy.py').write_text('copy_source = None\n')
        self.response = reply(resolved=old['pending'])
        self.review('recheck', files=['copy.py'])
        self.check(True)
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '--allow-empty', '-qm', 'new base')
        self.check(False)
        self.assertEqual(self.launch.call_count, 3)

    def test_missing_caller_can_be_supplied_once_without_an_unbounded_retry(self):
        self.response = reply(disposition='insufficient_evidence', gaps=['missing caller'])
        self.review()
        self.check(False)
        with self.assertRaisesRegex(runner.Blocked, 'Already examined'):
            self.review('recheck')
        self.response = reply()
        (self.home / 'caller.txt').write_text('Company uses renderTasks')
        self.review('recheck', context_lines=['.scratch/caller.txt:1-1'])
        self.check(True)
        (self.home / 'caller.txt').write_text('Company bypasses renderTasks')
        self.check(False)
        self.review('recheck', context_lines=['.scratch/caller.txt:1-1'])
        self.assertIn('Company bypasses renderTasks', self.launch.call_args.args[1])
        self.check(True)
        with self.assertRaises(runner.Blocked):
            self.review('recheck', context_lines=['.scratch/caller.txt:1-1'])
        self.assertEqual(self.launch.call_count, 3)

    def test_retargeted_proof_alias_cannot_reopen_unchanged_original_range(self):
        alias = self.home / 'alias.log'
        self.log.write_text('private\noriginal\nother output\n')
        alias.symlink_to(self.log)
        self.review(evidence_lines=['.scratch/alias.log:2-2'])
        alias.unlink()
        other = self.home / 'other.log'
        other.write_text('private\nnew result\n')
        alias.symlink_to(other)
        with self.assertRaises(runner.Blocked):
            self.review('recheck', evidence_lines=['.scratch/checks.log:2-3'])
        self.assertEqual(self.launch.call_count, 1)

    def test_legacy_string_requires_verified_resolution_despite_unrelated_change(self):
        (self.root / 'permissions.py').write_text('allow_guest = True\n')
        self.response = reply(findings=['permissions.py allows guests'])
        self.review(files=['permissions.py'])
        self.client.write_text('page_size = 9\n')
        self.response = reply()
        result = self.review('recheck', files=['permissions.py'])
        self.assertEqual(result['disposition'], 'changes_required')
        self.assertEqual(len(result['pending']), 1)
        self.check(False)

    def test_design_pass_does_not_approve_implementation(self):
        self.review(files=['client.py'], diffs=[], review_target='design')
        self.assertEqual(self.budget.check(self.root, 'design')['disposition'], 'passed')
        self.check(False)

    def test_changed_base_or_deleted_files_cannot_use_stale_diff(self):
        self.client.unlink()
        self.review()
        self.assertIn('deleted file', self.launch.call_args.args[1])
        self.check(True)
        self.client.write_text('page_size = 10\n')
        self.check(False)

    def test_hidden_staged_content_cannot_use_worktree_approval(self):
        self.client.write_text('unsafe = True\n')
        self.git('add', 'client.py')
        self.git('update-index', '--assume-unchanged', 'client.py')
        self.client.write_text('safe = True\n')
        with self.assertRaisesRegex(ValueError, 'staged content'):
            self.review(files=['client.py'], diffs=[])
        self.launch.assert_not_called()

    def test_hidden_staged_gitlink_blocks_review_and_local_approval(self):
        vendor = self.root / 'vendor'
        vendor.mkdir()
        self.git('-C', 'vendor', 'init', '-q')
        commit = ('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm')
        self.git('-C', 'vendor', *commit, 'submodule baseline', '--allow-empty')
        self.git('add', 'vendor')
        self.git(*commit, 'submodule')
        self.git('config', 'diff.ignoreSubmodules', 'all')
        self.review()
        self.git('add', 'client.py')
        self.check(True)
        self.git('-C', 'vendor', *commit, 'submodule change', '--allow-empty')
        with self.assertRaisesRegex(ValueError, 'gitlink.*vendor'):
            self.review('recheck', excluded=['vendor'])
        self.git('add', 'vendor')
        self.check(False)
        with self.assertRaisesRegex(ValueError, 'gitlink.*vendor'):
            self.review('recheck')
        self.git(*commit, 'merge both changes')
        with self.assertRaisesRegex(ValueError, 'gitlink.*vendor'):
            self.review('recheck', excluded=['vendor'])
        self.launch.assert_called_once()

    def test_later_clean_filter_staging_cannot_use_worktree_approval(self):
        (self.root / '.gitattributes').write_text('client.py filter=rewrite\n')
        self.git('add', '.gitattributes')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'attribute')
        self.review(files=['client.py'], diffs=[])
        self.check(True)
        for digit in (11, 20):
            with self.subTest(digit=digit):
                self.git('config', 'filter.rewrite.clean', f'sed s/10/{digit}/')
                self.git('add', '--renormalize', 'client.py')
                blob = subprocess.check_output(['git', '-C', str(self.root), 'show', ':client.py'])
                self.assertEqual(blob, f'page_size = {digit}\n'.encode())
                self.check(False)
                with self.assertRaisesRegex(ValueError, 'staged content'):
                    self.review('recheck', files=['client.py'], diffs=[])
        self.launch.assert_called_once()

    def test_crlf_worktree_can_match_staged_lf_blob(self):
        (self.root / '.gitattributes').write_text('client.py text eol=crlf\n')
        self.git('add', '.gitattributes')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'attribute')
        self.client.write_bytes(b'page_size = 10\r\n')
        self.review(files=['client.py'], diffs=[])
        self.git('add', 'client.py')
        blob = subprocess.check_output(['git', '-C', str(self.root), 'show', ':client.py'])
        self.assertEqual(blob, b'page_size = 10\n')
        self.check(True)

    def test_recheck_preserves_whole_caller_submitted_alongside_diff(self):
        caller = self.root / 'permissions.py'
        caller.write_text('allow_guest = False\n')
        self.git('add', 'permissions.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'caller')
        self.review(files=['permissions.py'])
        self.client.write_text('page_size = 9\n')
        with self.assertRaisesRegex(runner.Blocked, 'permissions.py'):
            self.review('recheck')
        self.launch.assert_called_once()
        self.assertEqual(self.review('recheck', files=['permissions.py'])['disposition'], 'passed')
        self.check(True)
        caller.write_text('allow_guest = True\n')
        self.check(False)

    def test_diff_elsewhere_cannot_replace_required_caller_lines(self):
        caller = self.root/'permissions.py'
        caller.write_text('allow = False\n' + '# details\n'*12)
        self.git('add', 'permissions.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'caller')
        self.review(context_lines=['permissions.py:1-1'])
        caller.write_text(caller.read_text()+'other = 3\n')
        self.client.write_text('page_size = 30\n')
        with self.assertRaisesRegex(runner.Blocked, 'caller'):
            self.review('recheck', diffs=['client.py', 'permissions.py'])
        self.launch.assert_called_once()

    def test_restored_whole_caller_remains_required_after_a_changed_revision(self):
        self.check_restored_caller(files=['permissions.py'])

    def test_restored_excerpt_remains_required_after_a_changed_revision(self):
        self.check_restored_caller(context_lines=['permissions.py:1-1'])

    def check_restored_caller(self, **initial):
        caller = self.root / 'permissions.py'
        caller.write_text('allow_guest = False\n')
        self.git('add', 'permissions.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'caller')
        self.review(**initial)
        caller.write_text('allow_guest = True\n')
        self.review('recheck', files=['permissions.py'])
        caller.write_text('allow_guest = False\n')
        self.client.write_text('page_size = 9\n')
        with self.assertRaisesRegex(runner.Blocked, 'permissions.py'):
            self.review('recheck')
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(self.review('recheck', files=['permissions.py'])['disposition'], 'passed')
        self.check(True)

    def test_deleted_staged_caller_uses_reviewed_index_blob(self):
        self.check_deleted_revision(staged=True)

    def test_deletion_after_baseline_uses_reviewed_caller_revision(self):
        self.check_deleted_revision(staged=False)

    def test_unstaging_before_whole_file_review_preserves_deletion_source(self):
        self.check_deleted_revision(staged=True, unstage=True)

    def test_pruned_index_edit_can_still_review_committed_deletion(self):
        import review_gate
        caller = self.root / 'permissions.py'
        caller.write_text('allow_guest = True\n')
        self.git('add', 'permissions.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'caller')
        self.review()
        caller.write_text('allow_guest = False\n')
        self.git('add', '-A')
        changed = ['client.py', 'permissions.py']
        self.review('recheck', diffs=changed, context_lines=['permissions.py:1-1'])
        oid = review_gate.git(self.root, 'rev-parse', ':permissions.py').decode().strip()
        caller.unlink()
        self.client.write_text('page_size = 16\n')
        self.git('add', '-A')
        original = review_gate.git
        def missing_blob(root, *args):
            if args == ('cat-file', 'blob', oid):
                raise subprocess.CalledProcessError(128, ['git', *args])
            return original(root, *args)
        with patch.object(review_gate, 'git', side_effect=missing_blob):
            self.review('recheck', diffs=changed)
        self.assertIn('-allow_guest = True', self.launch.call_args.args[1])
        self.check(True)

    def check_deleted_revision(self, staged, unstage=False):
        self.review()
        caller = self.root/'permissions.py'
        caller.write_text('allow_guest = False\n')
        self.client.write_text('page_size = 13\n')
        def commit():
            self.git('add', '-A')
            if not staged:
                self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'update')
        commit()
        changed = ['client.py', 'permissions.py']
        self.review('recheck', diffs=changed, context_lines=['permissions.py:1-1'])
        if unstage:
            self.git('restore', '--staged', '--', *changed)
            self.client.write_text('page_size = 17\n')
            self.review('recheck', files=['permissions.py'])
        caller.unlink()
        self.client.write_text('page_size = 14\n')
        commit()
        self.review('recheck', diffs=changed)
        self.assertIn('-allow_guest = False', self.launch.call_args.args[1])
        self.check(True)
        caller.write_text('allow_guest = True\n')
        self.check(False)

    def test_full_deletion_diff_supersedes_required_caller_excerpt(self):
        caller = self.root/'permissions.py'
        caller.write_text('allow_guest = False\n')
        self.git('add', 'permissions.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'caller')
        self.review(context_lines=['permissions.py:1-1'])
        caller.unlink()
        self.client.write_text('page_size = 11\n')
        self.review('recheck', diffs=['client.py', 'permissions.py'])
        self.assertIn('-allow_guest = False', self.launch.call_args.args[1])
        self.check(True)
        caller.write_text('allow_guest = True\n')
        self.check(False)

    def test_check_ticket_uses_reviewed_limit(self):
        (self.home/'workflow-budget.toml').write_text('[normal]\nsnapshot_bytes=4096')
        (self.home/'large.md').write_text('Task ID: scope\n'+'x'*20000)
        self.review(risk='complex', task_record='.scratch/large.md')
        result = subprocess.run([sys.executable, '-B', runner.__file__, '--task-record', '.scratch/large.md',
                                 '--phase', 'check'], cwd=self.root, env=dict(os.environ, CODEX_HOME=str(self.home)),
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_peak_compaction_retains_changes_and_explicit_caller_context(self):
        huge = '# ' + 'context ' * 2000
        self.client.write_text(huge + '\npage_size = 20\n')
        self.git('add', 'client.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'neighbor')
        self.client.write_text(huge + '\npage_size = 10\n')
        self.launch.side_effect = lambda *_, **kw: dict(thread=str(uuid4()), answer=self.response,
                                                       usage=dict(input_tokens=1900, output_tokens=100))
        self.review(context_lines=['client.py:2-2'])
        self.client.write_text(huge + '\npage_size = 11\n')
        r = self.review('recheck', context_lines=['client.py:2-2'])
        self.assertEqual(r['compactDiffs'], ['client.py'])
        prompt = self.launch.call_args.args[1]
        for text in ('-page_size = 20', '+page_size = 11', 'client.py#L2-L2', 'Company: 10 + 1'):
            self.assertIn(text, prompt)
        self.assertNotIn(huge, prompt)
        self.check(True)
        self.client.write_text('# changed\npage_size = 10\n')
        self.check(False)

    def test_failed_latest_attempt_cannot_fall_back_to_prior_pass(self):
        self.review()
        self.client.write_text('page_size = 11\n')
        self.launch.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.review('recheck')
        self.client.write_text('page_size = 10\n')
        self.check(False)

    def test_same_source_presented_as_whole_file_cannot_consume_another_call(self):
        self.review()
        with self.assertRaisesRegex(runner.Blocked, 'Material revision'):
            self.review('recheck', files=['client.py'], diffs=[])
        self.assertEqual(self.launch.call_count, 1)

    def test_new_base_reopens_unchanged_patch_once(self):
        self.review()
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '--allow-empty', '-qm', 'upstream merge')
        self.check(False)
        self.review('recheck')
        self.check(True)
        with self.assertRaisesRegex(runner.Blocked, 'Already examined'):
            self.review('recheck')
        self.assertEqual(self.launch.call_count, 2)

    def test_unverified_risk_and_malformed_answers_do_not_close(self):
        self.response = reply(disposition='unverified_risk', gaps=['No stale navigation probe'])
        self.review()
        self.check(False)
        self.log.write_text('private\nSuperseded request: no write\n')
        self.response = 'Looks good'
        self.assertEqual(self.review('recheck')['disposition'], 'invalid_response')
        self.check(False)

    def test_merged_caller_is_required_even_after_clean_commit(self):
        self.review()
        # First-version receipts captured HEAD before the baseline field existed.
        with closing(sqlite3.connect(self.budget.db)) as db, db:
            db.execute("UPDATE review_checks SET recipe=json_remove(recipe, '$.scope.baseline')")
        (self.root / 'permissions.py').write_text('allow_guest = True\n')
        self.git('add', 'permissions.py', 'client.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'merge access changes')
        self.check(False)
        with self.assertRaisesRegex(ValueError, 'permissions.py'):
            self.review('recheck', files=['client.py'], diffs=[])
        self.assertEqual(self.launch.call_count, 1)
        self.review('recheck', diffs=['client.py', 'permissions.py'])
        self.assertIn('allow_guest = True', self.launch.call_args.args[1])
        self.check(True)

    def test_file_mode_and_partial_staging_invalidate_approval(self):
        self.git('config', 'core.filemode', 'false')
        (self.root / 'api.py').write_text('from client import page_size\n')
        self.review(files=['client.py', 'api.py'], diffs=[])
        self.git('add', 'client.py')
        self.check(False)
        self.git('add', 'api.py')
        self.check(True)
        self.git('update-index', '--chmod=+x', 'client.py')
        self.check(False)

    def test_atomic_save_keeps_ticket_binding_but_invalidates_approval(self):
        ticket = self.home / 'ticket.md'
        ticket.write_text('Task ID: scope\nCreate Group')
        first = self.review(task_record='.scratch/ticket.md')
        replacement = self.home / 'temp.md'
        replacement.write_bytes(ticket.read_bytes())
        replacement.replace(ticket)
        self.check(True)
        replacement.write_text('Task ID: scope\nCreate Personal')
        replacement.replace(ticket)
        self.check(False)
        result = self.review('recheck', task_record='.scratch/ticket.md')
        self.assertEqual(result['task'], first['task'])
        self.assertIn('Create Personal', self.launch.call_args.args[1])
        self.check(True)

    def test_changed_criterion_on_same_ticket_requires_recheck(self):
        ticket = self.home / 'ticket.md'
        ticket.write_text('Task ID: scope\nCreate Group')
        self.review(task_record='.scratch/ticket.md')
        self.assertIn('Create Group', self.launch.call_args.args[1])
        self.check(True)
        ticket.write_text('Task ID: scope\nCreate Personal')
        self.check(False)
        self.client.write_text('page_size = 12\n')
        with self.assertRaisesRegex(runner.Blocked, 'bound --task-record'):
            self.review('recheck')
        self.review('recheck', task_record='.scratch/ticket.md')
        self.assertIn('Create Personal', self.launch.call_args.args[1])
        self.check(True)

    def test_prior_finding_cannot_disappear_by_excluding_committed_file(self):
        (self.root / 'permissions.py').write_text('allow_guest = True\n')
        self.response = reply(findings=['permissions.py allows guests'])
        self.review(files=['permissions.py'])
        self.git('add', 'permissions.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'integrate permissions')
        with self.assertRaisesRegex(runner.Blocked, 'previously reviewed'):
            self.review('recheck', excluded=['permissions.py'])
        self.check(False)
        self.assertEqual(self.launch.call_count, 1)

    def test_refreshed_original_proof_can_replace_stale_pass_only(self):
        self.review()
        self.log.write_text('private\nNew multi-page run succeeded\n')
        self.check(False)
        self.review('recheck')
        self.check(True)
        self.client.write_text('page_size = 5\n')
        self.response = reply(findings=['pagination too short'])
        self.review('recheck')
        self.check(False)
        self.assertEqual(self.launch.call_count, 3)

    def test_merged_caller_previously_given_as_context_cannot_be_excluded(self):
        caller = self.root / 'permissions.py'
        caller.write_text('guest = False\n')
        self.git('add', 'permissions.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'original caller')
        self.review(context_lines=['./permissions.py:1-1'])
        caller.write_text('guest = True\n')
        self.git('add', 'permissions.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'change caller')
        with self.assertRaisesRegex(runner.Blocked, 'previously reviewed'):
            self.review('recheck', excluded=['permissions.py'])
        self.assertEqual(self.launch.call_count, 1)
        self.check(False)
        self.review('recheck', diffs=['client.py', 'permissions.py'], context_lines=['permissions.py:1-1'])
        self.assertIn('guest = True', self.launch.call_args.args[1])
        self.check(True)

    def test_shifted_result_requires_stale_evidence_from_same_original_log(self):
        self.log.write_text('private\nold result\nother output\n')
        self.review()
        lines = ['.scratch/checks.log:2-3']
        with self.assertRaises(runner.Blocked):
            self.review('recheck', evidence_lines=lines)
        self.log.write_text('private\nnew test\nCompany page 2: one row\n')
        self.check(False)
        (self.home / 'other.log').write_bytes(self.log.read_bytes())
        with self.assertRaises(runner.Blocked):
            self.review('recheck', evidence_lines=['.scratch/other.log:2-3'])
        self.response = reply(evidence=['.scratch/checks.log#L2-L3'])
        self.review('recheck', evidence_lines=lines)
        self.assertEqual(self.launch.call_count, 2)
        self.assertIn('Company page 2: one row', self.launch.call_args.args[1])
        self.check(True)

    def test_retargeted_context_alias_still_protects_original_caller(self):
        caller = self.root / 'permissions.py'
        caller.write_text('guest = False\n')
        self.git('add', 'permissions.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'original caller')
        alias = self.home / 'caller.py'
        alias.symlink_to(caller)
        self.review(context_lines=['.scratch/caller.py:1-1'])
        self.assertIn('permissions.py#L1-L1', self.launch.call_args.args[1])
        self.check(True)
        alias.unlink()
        alias.symlink_to(self.client)
        self.check(False)
        caller.write_text('guest = True\n')
        self.git('add', 'permissions.py')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'changed caller')
        with self.assertRaisesRegex(runner.Blocked, 'previously reviewed'):
            self.review('recheck', excluded=['permissions.py'])
        # A legacy receipt cannot reconstruct the alias after it has moved.
        with closing(sqlite3.connect(self.budget.db)) as db, db:
            db.execute("UPDATE review_checks SET recipe=json_remove(recipe, '$.contextPaths')")
        with self.assertRaisesRegex(runner.Blocked, 'Original caller paths'):
            self.review('recheck', excluded=['permissions.py'])
        self.assertEqual(self.launch.call_count, 1)
        self.review('recheck', diffs=['client.py', 'permissions.py'], context_lines=['permissions.py:1-1'])
        self.assertIn('guest = True', self.launch.call_args.args[1])
        self.check(True)

    def test_literal_suffix_staged_material_supported_without_key_collision(self):
        name = 'report#L2-L2'
        (self.root / name).write_text('first revision')
        self.git('add', 'client.py', name)
        self.review(diffs=['client.py', name])
        self.assertIn('first revision', self.launch.call_args.args[1])
        self.check(True)
        (self.root / name).write_text('second revision')
        self.git('add', name)
        self.check(False)
        self.review('recheck', files=[name])
        self.check(True)

    def test_literal_filename_cannot_replace_excerpt_or_consume_budget(self):
        self.review()
        (self.home / 'checks.log#L2-L2').write_text('different outcome\n')
        with self.assertRaisesRegex(runner.Blocked, 'Ambiguous excerpt'):
            self.review('recheck', evidence_lines=[], evidence=['.scratch/checks.log#L2-L2'])
        self.assertEqual(self.launch.call_count, 1)
        self.check(True)
