"""Real process and hook fixtures. No account, model or network required."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from io import StringIO
import hashlib
import importlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import cli_budget as guard
from review_policy import Blocked
from role_spawn import configured_settings


class BatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.output = self.root / 'run'
        self.enterContext(patch.object(guard, 'home', return_value=self.root))
        self.enterContext(patch.object(guard, '_batch', None))
        guard.begin_batch(self.output)
        self.configure()

    def configure(self, options='tokens=3000\noverhead_tokens=100'):
        (self.root / 'workflow-budget.toml').write_text('[regression]\n' + options)

    def records(self):
        return json.loads((self.output / guard.LEDGER).read_text())

    def turn(self, name, prompt='test input', model='fixture', payload=None):
        if payload is None:
            payload = json.dumps(dict(type='turn.completed', usage=dict(input_tokens=1200,
                                 cached_input_tokens=500, output_tokens=200)))
        path = self.output / name
        path.mkdir(exist_ok=True)
        return guard.run_cli([sys.executable, '-c', f'print({payload!r})'], self.root, os.environ.copy(),
                             prompt, path/'events.jsonl', path/'stderr.txt', model)

    def test_default_batch_tracks_usage_past_old_limits(self):
        self.configure('timeout_seconds=42')
        self.turn('first')
        rows = self.records()
        rows[0].update(tokens=900000, seconds=5000)
        guard.save(self.output / guard.LEDGER, rows)
        self.turn('next')
        self.assertEqual(sum(r['tokens'] for r in self.records()), 901400)
        with self.assertRaisesRegex(Blocked, 'Repeated'):
            self.turn('next')

    def test_usage_spike_on_an_uncapped_batch_is_reported(self):
        self.configure('timeout_seconds=10')
        self.turn('initial')
        self.turn('expensive', payload=json.dumps(dict(type='turn.completed',
                  usage=dict(input_tokens=110000, output_tokens=200))))
        self.assertTrue(self.records()[-1]['usageSpike'])
        self.assertTrue(self.records()[-1]['warning'])
        self.turn('new-case')
        self.assertFalse(self.records()[-1]['warning'])

    def test_old_quota_settings_do_not_gate_a_batch(self):
        self.configure('seconds=1\ntokens=1\nwarning_percent=1\ntimeout_seconds=15')
        self.turn('first')
        self.turn('second')
        self.assertEqual(sum(row['tokens'] for row in self.records()), 2800)
        self.assertFalse(self.records()[-1]['warning'])

    def test_usage_across_cases_and_reopened_checkpoint(self):
        self.turn('first')
        self.turn('second')
        self.assertEqual(sum(r['tokens'] for r in self.records()), 2800)
        self.assertFalse(self.records()[-1]['warning'])
        previous = self.output
        self.output = self.root/'new'
        guard.begin_batch(self.output, previous)
        self.turn('third', 'x'*600)
        self.assertEqual(sum(r['tokens'] for r in self.records()), 4200)
        with patch.object(guard.subprocess, 'Popen') as start:
            with self.assertRaisesRegex(Blocked, 'Repeated'):
                self.turn('first')
            start.assert_not_called()

    def test_missing_usage_costs_estimate_and_bad_completion_stops_batch(self):
        self.turn('first', payload='{"type":"turn.completed"}')
        self.assertTrue(self.records()[0]['estimated'])
        self.assertGreater(self.records()[0]['tokens'], 100)
        with self.assertRaisesRegex(Blocked, 'one successful'):
            self.turn('second', payload='{"type":"turn.failed"}')
        self.assertEqual(self.records()[1]['state'], 'failed')
        with self.assertRaisesRegex(Blocked, 'Prior CLI'):
            self.turn('next')
        with self.assertRaisesRegex(Blocked, 'Unsettled'):
            guard.begin_batch(self.root/'resume', self.output)

    def test_ambiguous_completion_stays_blocked_even_with_diagnosis(self):
        with self.assertRaises(Blocked):
            self.turn('partial', payload='{"type":"turn.started"}')
        with self.assertRaisesRegex(Blocked, 'Unsettled'):
            guard.begin_batch(self.root/'resume', self.output, diagnosis='corrected input')

    def test_timeout_preserves_reported_usage(self):
        def hang(*args, **kwargs):
            (self.output/'hung/events.jsonl').write_text('{"type":"turn.completed","usage":{"input_tokens":1240,"output_tokens":30}}')
            raise subprocess.TimeoutExpired('fixture', 3)
        with patch.object(guard.subprocess, 'Popen') as proc, patch.object(guard, 'stop_process'):
            proc.return_value.communicate.side_effect = hang
            with self.assertRaises(subprocess.TimeoutExpired):
                self.turn('hung')
        self.assertEqual(self.records()[0]['tokens'], 1270)

    def test_cross_process_continuation_only_spends_once(self):
        self.turn('first')
        code = '''from pathlib import Path
import sys,cli_budget as guard
prior, output = map(Path,sys.argv[1:])
try:
    guard.begin_batch(output,prior)
    guard.reserve(output/guard.LEDGER,'new','changed','model',dict(tokens=3000,seconds=100,timeout_seconds=20,overhead_tokens=10))
except guard.Blocked:
    print('blocked')
else:
    print('reserved')'''
        def run(i):
            return subprocess.check_output([sys.executable, '-B','-c',code,str(self.output),str(self.root/str(i))],
                                           cwd=Path(__file__).parent,text=True,timeout=30).strip()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(run, [1,2]))
        self.assertEqual(sorted(outcomes), ['blocked','reserved'])
        loser = self.root / str(outcomes.index('blocked') + 1)
        with self.assertRaisesRegex(Blocked, 'continuation claim'):
            guard.begin_batch(self.root / 'fork', loser)

    def test_unclaimed_legacy_continuation_cannot_be_resumed_from_its_copies(self):
        old = self.root / 'old'
        old.mkdir()
        event = '{"type":"turn.completed","usage":{"input_tokens":45,"output_tokens":17}}'
        (old / '01-shape.jsonl').write_text(event)
        pending = self.root / 'pending'
        guard.begin_batch(pending, old)
        (pending / '01-shape.jsonl').write_text(event)
        for copied_ledger in (True, False):
            with self.subTest(copied_ledger=copied_ledger):
                if not copied_ledger:
                    (pending / guard.LEDGER).unlink()
                with self.assertRaisesRegex(Blocked, 'continuation claim'):
                    guard.begin_batch(self.root / f'fork-{copied_ledger}', pending)

    def test_claimed_continuations_can_chain_without_resetting_usage(self):
        self.turn('first')
        for number, stage in enumerate(('second', 'third'), 2):
            prior = self.output
            self.output = self.root / stage
            guard.begin_batch(self.output, prior)
            self.turn(stage)
            self.assertEqual(sum(row['tokens'] for row in self.records()), number * 1400)
        with self.assertRaisesRegex(Blocked, 'Repeated'):
            self.turn('second')
        (self.output / '01-shape.jsonl').write_text('{"type":"turn.completed"}')
        (self.output / guard.LEDGER).unlink()
        with self.assertRaisesRegex(Blocked, 'checkpoint usage ledger'):
            guard.begin_batch(self.root / 'missing-ledger', self.output)

    def test_loop_rejects_a_losing_archive_written_before_origin_tracking(self):
        import test_workflow_loop as loop
        self.turn('original')
        prior = self.output
        self.output = self.root / 'winner'
        guard.begin_batch(self.output, prior)
        self.turn('new')
        loser = self.root / 'loser'
        loser.mkdir()
        (loser / 'result.json').write_text(json.dumps({
            'status': 'failed', 'resumedFrom': str(prior / 'result.json'),
            'prefixPhases': [{'phase': '02-plan'}], 'phases': [],
        }), encoding='utf-8')
        (loser / '02-plan.jsonl').write_text('{"type":"turn.completed"}', encoding='utf-8')
        guard.save(loser / guard.LEDGER, self.records()[:-1])
        for copied_ledger in (True, False):
            with self.subTest(copied_ledger=copied_ledger):
                if not copied_ledger:
                    (loser / guard.LEDGER).unlink()
                args = ['loop', '--output', str(self.root / f'fork-{copied_ledger}'),
                        '--resume-after-plan', str(loser)]
                with patch.object(sys, 'argv', args), self.assertRaisesRegex(Blocked, 'continuation claim'):
                    loop.main()

    def test_loop_recovers_fixed_configuration_without_repeating_plan(self):
        import test_workflow_loop as loop
        config = self.root/'config.toml'
        config.write_text('model = "fixture"\n')
        self.enterContext(patch.object(os, 'environ', dict(os.environ, CODEX_HOME=str(self.root))))
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.object(loop.shutil, 'which', return_value='fixture'))
        self.enterContext(patch.object(loop, 'fixture_git_acl'))
        self.enterContext(patch.object(loop, 'assert_threshold_question'))
        self.enterContext(patch.object(loop, 'read_skill', return_value=True))
        self.enterContext(patch.object(loop, 'contracts', return_value={
            '01': dict(status='open'), '02': dict(status='blocked', blocked={'01'})}))
        self.enterContext(patch.object(loop, 'acceptance', return_value=False))
        # No external team skill or model required. Exercise the real loop and ledger.
        self.enterContext(patch.object(loop, 'skill_file', return_value=Path(__file__)))
        calls, prompts = [], []
        def turn(cli, root, output, label, prompt, *args, **kwargs):
            prompts.append(prompt)
            calls.append(label)
            event = 'turn.failed' if len(calls) == 3 else 'turn.completed'
            loop.put(output, label+'.last.txt', 'fixture')
            guard.run_cli([sys.executable, '-c', 'print(' + repr(json.dumps(dict(type=event))) + ')'],
                          root, os.environ.copy(), prompt, output/(label+'.jsonl'), output/(label+'.err'), 'fixture')
            return [], 'offline'
        self.enterContext(patch.object(loop, 'cli_turn', side_effect=turn))
        def run(folder, *args):
            with patch.object(sys, 'argv', ['loop', '--output', str(folder), *args]), self.assertRaises(SystemExit) as exit:
                loop.main()
            self.assertEqual(exit.exception.code, 1)
            return json.loads((folder/'result.json').read_text(encoding='utf-8'))
        prior = self.root/'original'
        run(prior)
        original = json.loads((prior/guard.LEDGER).read_text())
        config.write_text('model = "fixture"\nmodel_provider = "fixed"\n')
        resumed = self.root/'fixed'
        result = run(resumed, '--resume-after-plan', str(prior), '--diagnosis', 'fixed CLI provider')
        self.assertEqual(calls, ['01-shape','02-plan','03-build-first','03-build-first'])
        self.assertIn('First vertical slice failed actual entry acceptance', result['error'])
        ledger = json.loads((resumed/guard.LEDGER).read_text())
        self.assertEqual(ledger[:2], original[:2])
        self.assertEqual([r['state'] for r in ledger[2:]], ['reconciled','returned'])
        self.assertEqual(ledger[2]['digest'], ledger[3]['digest'])
        self.assertEqual(result['phases'][0]['phase'], '03-build-first')
        self.assertTrue(result['fixtureRemoved'])
        config.write_text('model = "changed"')
        with self.assertRaisesRegex(Blocked, 'Repeated'):
            guard.reserve(resumed/guard.LEDGER, ledger[0]['stage'], prompts[0], 'changed', {})

    def test_loop_recovers_failed_review_from_validated_first_slice(self):
        self.resume_first_slice('04-review-fail')

    def test_loop_recovers_failed_fix_without_repeating_completed_review(self):
        self.resume_first_slice('05-fix')

    def resume_first_slice(self, failed_phase):
        import test_workflow_loop as loop

        config = self.root / 'config.toml'
        config.write_text('model = "fixture"\n')
        self.enterContext(patch.object(os, 'environ', dict(os.environ, CODEX_HOME=str(self.root))))
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.object(loop.shutil, 'which', return_value='fixture'))
        self.enterContext(patch.object(loop, 'fixture_git_acl'))
        self.enterContext(patch.object(loop, 'assert_threshold_question'))
        self.enterContext(patch.object(loop, 'read_skill', return_value=True))
        self.enterContext(patch.object(loop, 'skill_file', return_value=Path(__file__)))
        self.enterContext(patch.object(loop, 'incremental_coverage', return_value='simulated'))
        statuses = ['open', 'blocked']
        self.enterContext(patch.object(loop, 'contracts', side_effect=lambda *args, **kwargs: {
            '01': dict(status=statuses[0], blocked=set()),
            '02': dict(status=statuses[1], blocked={'01'}),
        }))
        calls = []
        checked_source = None

        def turn(cli, root, output, label, prompt, *args, **kwargs):
            nonlocal checked_source
            failed = label == failed_phase and label not in calls
            calls.append(label)
            identity = label if 'review' in label else 'author'
            events = [
                dict(type='thread.started', thread_id=identity),
                dict(type='turn.failed' if failed else 'turn.completed',
                     usage=dict(input_tokens=200, output_tokens=15)),
            ]
            payload = '\n'.join(map(json.dumps, events))
            guard.run_cli([sys.executable, '-c', f'print({payload!r})'], root, os.environ.copy(),
                          prompt, output / (label + '.jsonl'), output / (label + '.err'), 'fixture')
            answer = 'fixture'
            if 'review' in label:
                finding = label == '04-review-fail'
                answer = json.dumps(dict(
                    disposition='changes_required' if finding else 'passed',
                    findings=[dict(file='cli.py', reason='Incorrect threshold comparison')] if finding else [],
                    coverage=[dict(lens=lens, files=['cli.py', '.audit/threshold-results.txt'] if finding else ['cli.py'],
                                   check='Checked the threshold behavior',
                                   result='findings' if finding else 'no_findings')
                              for lens in loop.REVIEW_LENSES]))
            loop.put(output, label + '.last.txt', answer)
            if label == '03-build-first':
                loop.put(root, '.audit/threshold-results.txt', 'threshold 100')
                checked_source = (root / 'cli.py').read_text(encoding='utf-8').replace(
                    '    return json.dumps(payload)',
                    "    from decimal import Decimal\n"
                    "    def flag(row):\n"
                    "        if 'notify_required' in row:\n"
                    "            return row\n"
                    "        return dict(row, notify_required=Decimal(row['amount']) > 100)\n"
                    "    return json.dumps([flag(row) for row in payload] if isinstance(payload, list) else flag(payload))")
            if label in ('03-build-first', '05-fix', '06-scope-change', '07-next'):
                statuses[0] = 'done' if label == '07-next' else 'in-progress'
                source = checked_source
                if label in ('06-scope-change', '07-next'):
                    source = source.replace(' > 100', ' > 200')
                if label == '07-next':
                    source = source.replace("commands.add_parser('list')",
                                            "commands.add_parser('list').add_argument('--notify-only', action='store_true')")
                    source = source.replace('    print(render(result))',
                                            "    if getattr(args, 'notify_only', False):\n"
                                            "        result = [row for row in json.loads(render(result)) if row['notify_required']]\n"
                                            "    print(render(result))")
                loop.put(root, 'cli.py', source)
            if label == '06-close-first':
                statuses[0] = 'done'
            if label in ('02-plan', '06-scope-change', '09-ship'):
                threshold = '100' if label == '02-plan' else '200'
                loop.put(root, '.scratch/invoice-alert/spec.md', threshold + '\nA1 EMPTY-FILTER\n')
                loop.put(root, '.scratch/invoice-alert/issues/01-sample.md', '- [x] A1 EMPTY-FILTER\n')
            if label == '09-ship':
                statuses[:] = ['done', 'done']
                loop.git(root, 'add', '--', 'cli.py')
                loop.git(root, 'commit', '-qm', 'test: ship fixture')
            return [], identity

        self.enterContext(patch.object(loop, 'cli_turn', side_effect=turn))

        def run(folder, *args):
            with patch.object(sys, 'argv', ['loop', '--output', str(folder), *args]), self.assertRaises(SystemExit) as exit:
                loop.main()
            result = json.loads((folder / 'result.json').read_text(encoding='utf-8'))
            return exit.exception.code, result

        original = self.root / 'original'
        code, first = run(original)
        self.assertEqual(code, 1)
        self.assertIn(failed_phase + '.jsonl', first['error'])
        index = 3 if failed_phase == '04-review-fail' else 4
        prior = json.loads((original / guard.LEDGER).read_text(encoding='utf-8'))
        self.assertEqual([row['state'] for row in prior], ['returned'] * index + ['failed'])
        self.assertEqual([row['tokens'] for row in prior], [215] * (index + 1))
        self.assertFalse(prior[index]['estimated'])
        self.assertIn('_boundary_decimal', (original / 'artifacts/cli.py').read_text(encoding='utf-8'))

        config.write_text('model = "fixture"\nmodel_provider = "fixed"\n')
        resumed = self.root / 'fixed'
        code, result = run(resumed, '--resume-after-first', str(original), '--diagnosis', 'fixed CLI provider')
        self.assertEqual(code, 0, result.get('error'))
        self.assertEqual(calls, [
            '01-shape', '02-plan', '03-build-first', '04-review-fail', failed_phase, '05-fix',
            '06-review-first-pass', '06-close-first', '06-scope-change', '06-review-changed-pass',
            '07-next', '08-review-full-pass', '09-ship',
        ])
        self.assertEqual(result['prefixPhases'], first['phases'])
        self.assertTrue(result['fixtureRemoved'])
        self.assertEqual(result['committed'], ['cli.py'])
        self.assertEqual(loop.snapshot(original / 'artifacts'), first['archiveHashes'])
        ledger = json.loads((resumed / guard.LEDGER).read_text(encoding='utf-8'))
        self.assertEqual(ledger[:index], prior[:index])
        self.assertEqual(ledger[index], dict(prior[index], state='reconciled', diagnosis='fixed CLI provider'))
        self.assertEqual(ledger[index]['digest'], ledger[index+1]['digest'])
        self.assertTrue(all(row['state'] == 'returned' for row in ledger[index+1:]))

    def test_confirmed_failure_resume_retains_cost_and_duplicate_guard(self):
        with self.assertRaises(Blocked):
            self.turn('failed', payload='{"type":"turn.failed"}')
        original = self.records()[0]['tokens']
        prior = self.output
        self.output = self.root/'continued'
        guard.begin_batch(self.output, prior, diagnosis='fixed invalid input')
        with self.assertRaisesRegex(Blocked, 'Repeated'):
            self.turn('failed')
        self.turn('failed', prompt='new input')
        self.assertEqual(self.records()[0]['tokens'], original)
        self.assertEqual(self.records()[0]['state'], 'reconciled')

    def test_each_stage_receives_the_full_configured_timeout(self):
        limits = dict(tokens=1000, seconds=1800, overhead_tokens=10, timeout_seconds=1100)
        for name, duration in [('first', 1100), ('second', 1100)]:
            _, timeout = guard.reserve(self.output/guard.LEDGER, name, 'body', 'mock', limits)
            self.assertEqual(timeout, duration)

    def test_unread_large_input_cannot_delay_single_call_timeout(self):
        self.configure('timeout_seconds=1')
        # This fixture has no descendants. Sandboxed Windows may deny taskkill /T.
        def stop_fixture(proc):
            proc.kill()
            proc.wait(timeout=3)
        started = time.monotonic()
        with patch.object(guard, 'stop_process', stop_fixture), self.assertRaises(subprocess.TimeoutExpired):
            guard.run_cli([sys.executable, '-I', '-c', 'import time; time.sleep(8)'],
                          self.root, os.environ.copy(), 'x' * 1048576,
                          self.output/'events.jsonl', self.output/'stderr.txt', 'fixture')
        self.assertLess(time.monotonic() - started, 7)
        self.assertEqual(self.records()[0]['state'], 'failed')

    def test_cancel_stops_child_and_preserves_pending_charge(self):
        self.configure('timeout_seconds=3')
        with patch.object(guard.subprocess, 'Popen') as launch, patch.object(guard, 'stop_process') as stop:
            proc = launch.return_value
            proc.communicate.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                self.turn('test')
            proc.communicate.assert_called_once_with(timeout=3)
            stop.assert_called_once_with(proc)
        self.assertEqual(self.records()[0]['state'], 'failed')
        with self.assertRaisesRegex(Blocked, 'Unsettled'):
            guard.begin_batch(self.root/'resume', self.output, diagnosis='unknown outcome')

    def test_simultaneous_reservations_record_distinct_stages_once(self):
        limits = dict(tokens=150, seconds=20, overhead_tokens=100, timeout_seconds=10)
        def reserve(stage):
            try:
                guard.reserve(self.output/guard.LEDGER, stage, 'body', 'mock', limits)
                return True
            except Blocked:
                return False
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(reserve, list(range(6))*2)), 6)

    def test_astra_and_sol_share_the_batch_ledger(self):
        self.turn('first', model='gpt-6.3-astra')
        self.turn('second', model='gpt-6.2-sol')
        self.assertEqual([r['model'] for r in self.records()], ['gpt-6.3-astra', 'gpt-6.2-sol'])
        self.turn('third', 'x'*600, model='GPT-6.2-Astra')
        self.assertEqual(sum(row['tokens'] for row in self.records()), 4200)

    def test_comparison_selects_models_without_extra_authorization(self):
        import test_architect_comparison as comparison
        output = self.root / 'comparison'
        args = ['compare', '--output', str(output), '--model', comparison.SOL[1],
                '--model', comparison.ASTRA, '--model', comparison.ASTRA]
        def result(root, output, model, files, *args):
            return dict(status='returned', thread=model, inputSha256=comparison.snapshot(root, files)[0])
        with patch.object(sys, 'argv', args), patch.object(comparison, 'compare', side_effect=result):
            comparison.main()
        self.assertEqual(json.loads((output/'sessions.json').read_text())['threads'],
                         [comparison.SOL[1], comparison.ASTRA])

    def test_old_checkpoint_imports_usage_and_rejects_invented_balance(self):
        old = self.root/'old'
        old.mkdir()
        event = dict(type='turn.completed', usage=dict(input_tokens=45, output_tokens=17))
        (old/'01-shape.jsonl').write_text(json.dumps(event))
        self.output = self.root/'continued'
        guard.begin_batch(self.output, old)
        self.assertEqual(self.records()[0]['tokens'], 62)
        (old/'02-plan.jsonl').write_text('{"type":"turn.started"}')
        with self.assertRaisesRegex(Blocked, 'one successful'):
            guard.begin_batch(self.root/'incomplete', old)
        rows = self.records()
        rows[0]['seconds'] = -1
        (self.output/guard.LEDGER).write_text(json.dumps(rows))
        with self.assertRaisesRegex(Blocked, 'Invalid checkpoint'):
            guard.begin_batch(self.root/'again', self.output)

    def test_live_suites_require_explicit_selection(self):
        for name in ['test_workflow_autonomy', 'test_workflow_shaping', 'test_workflow_cleanup',
                     'test_stacked_delivery', 'test_workflow_roles']:
            driver = importlib.import_module(name)
            args = ['--case', 'integration'] if name == 'test_workflow_roles' else []
            path = self.root / name
            with self.subTest(name=name), patch.object(sys, 'argv', [name, '--output', str(path), *args]), \
                    patch.object(guard.subprocess, 'Popen') as launch, patch.object(sys, 'stderr'), \
                    self.assertRaises(SystemExit) as result:
                driver.main()
            self.assertEqual(result.exception.code, 2)
            launch.assert_not_called()
            self.assertFalse(path.exists())


class NativeGuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.registry = self.root/'projects.json'
        self.registry.write_text(json.dumps([str(self.root)]))
        self.event = dict(hook_event_name='PreToolUse', tool_name='spawn_agent', cwd=str(self.root),
                          session_id='parent', tool_use_id='first', tool_input=dict(configured_settings('worker'),
                          task_name='workflow_worker__task', message='Workflow role: worker\nFix invoice 100'))

    def hook(self, **options):
        command = [sys.executable, '-B', str(Path(__file__).with_name('role_spawn.py')),
                   '--hook', '--project-list', str(self.registry)]
        raw = subprocess.check_output(command, input=json.dumps({**self.event, **options}), text=True,
                                      env=dict(os.environ, CODEX_HOME=str(self.root)), timeout=20)
        if raw:
            self.assertEqual(json.loads(raw)['hookSpecificOutput']['permissionDecision'], 'deny')
        return raw

    def test_duplicate_and_cycle_blocked_but_new_evidence_and_other_sessions_allowed(self):
        self.assertFalse(self.hook())
        self.assertFalse(self.hook())  # The same PreToolUse notification.
        self.assertIn('already', self.hook(tool_use_id='second'))
        args = self.event['tool_input']
        self.assertFalse(self.hook(tool_use_id='new', tool_input={**args, 'message': args['message']+' with log v2'}))
        self.assertIn('already', self.hook(tool_use_id='third'))
        self.assertFalse(self.hook(session_id='other', tool_use_id='fourth'))
        self.assertFalse(self.hook(cwd=str(self.root.parent), tool_use_id='fifth'))
        self.assertNotIn(b'Fix invoice', (self.root/'workflow-dispatch.sqlite').read_bytes())

    def test_followup_reuses_initial_assignment_without_replaying_role_instructions(self):
        for role in ('explorer', 'researcher', 'worker'):
            with self.subTest(role=role):
                self.register_child(role)
                template = configured_settings(role, template=True)
                body = 'Trace change #42 in src/page.py'
                request = dict(template, message=template['message'] + '\n' + body)
                self.assertFalse(self.hook(tool_input=request))
                self.assertFalse(self.hook(tool_input=request))
                args = dict(target='/root/' + template['task_name'], message=body)
                self.assertIn('already', self.hook(tool_name='followup_task', tool_use_id='again', tool_input=args))
                self.assertFalse(self.hook(tool_name='followup_task', tool_use_id='new',
                                           tool_input=dict(args, message=body + ' with evidence v2')))
                self.assertIn('already', self.hook(tool_name='followup_task', tool_use_id='wrapped',
                    tool_input=dict(args, message=f'Workflow role: {role}\r\n{body} with evidence v2')))

    def test_previous_template_notification_does_not_reserve_twice(self):
        template = configured_settings('worker', template=True)
        template['message'] += 'Check the original ticket'
        def digest(value):
            return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()
        path = self.root/'workflow-dispatch.sqlite'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE handoffs(digest TEXT PRIMARY KEY, invocation TEXT)')
            db.execute('INSERT INTO handoffs VALUES (?, ?)',
                       (digest(['parent', template['task_name'], template['message']]), digest('first')))
        self.assertFalse(self.hook(tool_input=template))
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM handoffs').fetchone(), (1,))

    def register_child(self, role):
        pair = configured_settings(role)
        with closing(sqlite3.connect(self.root/'state_1.sqlite')) as db, db:
            db.executescript("""CREATE TABLE IF NOT EXISTS threads(id PRIMARY KEY,model,reasoning_effort,agent_path);
                CREATE TABLE IF NOT EXISTS thread_spawn_edges(parent_thread_id,child_thread_id,status);
                INSERT OR IGNORE INTO threads(id) VALUES('parent');""")
            db.execute("INSERT INTO thread_spawn_edges VALUES('parent',?,'open')", (role,))
            db.execute("INSERT INTO threads VALUES(?,?,?,?)",
                       (role, pair['model'], pair['reasoning_effort'], f'/root/workflow_{role}__task'))

    def test_followup_canonical_path_and_model_validation_precede_reservation(self):
        self.register_child('worker')
        args = dict(target='workflow_worker__task', message='New run log 17')
        self.assertFalse(self.hook(tool_name='followup_task', tool_input=args))
        args['target'] = '/root/' + args['target']
        self.assertIn('already', self.hook(tool_name='collaboration.followup_task',
                                           tool_use_id='second', tool_input=args))
        self.assertFalse(self.hook(tool_name='followup_task', tool_use_id='new',
                                   tool_input={**args, 'message':'new log 18'}))
