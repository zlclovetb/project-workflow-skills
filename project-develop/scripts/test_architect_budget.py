"""Offline contracts. Never launch a real model in unittest discovery."""
from uuid import uuid4
import json
import subprocess
import architect_run
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from architect_run import Budget, Blocked, snapshot, run_once, cli_answer, project_id


class ArchitectBudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / 'ledger.sqlite'
        self.file = self.root / 'service.py'
        self.file.write_text('x = 1')
        self.budget = Budget(self.db, 'project', 'issue-7')
        self.launch = Mock(side_effect=lambda *_: {'thread': str(uuid4()), 'answer': 'findings', 'usage': {}})

    def run_phase(self, phase, budget=None, launch=None):
        return run_once(budget or self.budget, phase, self.root, ['service.py'], launch or self.launch)

    def test_no_progress_and_returning_to_an_old_version_never_dispatch(self):
        self.run_phase('review')
        for mode in ['review', 'recheck']:
            with self.assertRaises(Blocked):
                self.run_phase(mode)
        self.file.write_text('x = 2')
        self.run_phase('recheck')
        self.file.write_text('x = 1')
        with self.assertRaises(Blocked):
            self.run_phase('recheck')
        self.assertEqual(self.launch.call_count, 2)

    def test_caps_survive_reopen_and_rename(self):
        self.run_phase('design')
        self.run_phase('review')
        for x in range(2, 6):
            self.file.write_text(f'x = {x}')
            reopened = Budget(self.db, 'project', 'ISSUE-7')
            if x < 4:
                self.run_phase('recheck', reopened)
            else:
                for phase in ['design', 'review', 'recheck']:
                    with self.assertRaises(Blocked):
                        self.run_phase(phase, reopened)
        self.assertEqual(self.launch.call_count, 4)
        self.run_phase('review', Budget(self.db, 'other', 'issue-7'))

    def test_concurrent_sessions_get_one_permit(self):
        def acquire(_):
            try:
                self.run_phase('review', Budget(self.db, 'project', 'issue-7'))
                return True
            except Blocked:
                return False
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(acquire, range(16))), 1)
        self.assertEqual(self.launch.call_count, 1)

    def test_inflight_crash_and_failure_stop_other_phases(self):
        self.budget.reserve('design', 'v1')
        with self.assertRaises(Blocked):
            self.run_phase('review', Budget(self.db, 'project', 'issue-7'))
        other = Budget(self.db, 'project', 'issue-8')
        with self.assertRaises(TimeoutError):
            self.run_phase('review', other, Mock(side_effect=TimeoutError))
        self.file.write_text('new evidence')
        with self.assertRaises(Blocked):
            self.run_phase('recheck', other)
        self.launch.assert_not_called()

    def test_recheck_needs_review_and_design_cannot_follow_review(self):
        with self.assertRaises(Blocked):
            self.run_phase('recheck')
        self.run_phase('review')
        with self.assertRaises(Blocked):
            self.run_phase('design')

    def test_changed_inputs_invalidate_result(self):
        def change(_):
            self.file.write_text('new revision')
            return {'answer': 'ok', 'thread': 'different'}
        with self.assertRaises(Blocked):
            self.run_phase('review', launch=change)
        with self.assertRaises(Blocked):
            self.run_phase('recheck')

    def test_invalid_inputs_and_corrupt_ledger_fail_closed(self):
        for files in ([], ['../outside'], ['service.py', './service.py']):
            with self.assertRaises((Blocked, ValueError)):
                snapshot(self.root, files)
        self.db.write_bytes(b'invalid database')
        with self.assertRaises(sqlite3.DatabaseError):
            self.run_phase('review')
        self.launch.assert_not_called()


    def test_distinct_processes_migrate_a_legacy_ledger_and_share_one_reservation(self):
        with sqlite3.connect(self.db) as old:
            old.execute("""CREATE TABLE calls(id INTEGER PRIMARY KEY, project TEXT NOT NULL,
                task TEXT NOT NULL, phase TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
                started TEXT DEFAULT CURRENT_TIMESTAMP, thread TEXT UNIQUE)""")
        old.close()
        script = """from architect_run import Budget, Blocked
import sys
try:
    Budget(sys.argv[1], 'project', 'issue-7').reserve('review', sys.argv[2])
    print('reserved')
except Blocked:
    print('stopped')
"""
        def invoke(index):
            return subprocess.check_output([sys.executable, '-B', '-c', script, str(self.db), str(index)],
                                           cwd=Path(__file__).parent, text=True, timeout=15).strip()
        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(invoke, range(6)))
        self.assertEqual(results.count('reserved'), 1)
        self.assertEqual(results.count('stopped'), 5)
        self.assertEqual(invoke('after-restart'), 'stopped')

    def test_changed_subdirectory_and_original_task_use_same_ledger_key(self):
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        sub = self.root/'feature'
        sub.mkdir()
        self.assertEqual(project_id(self.root), project_id(sub))
        (sub / 'service.py').write_text('source')
        self.assertEqual(snapshot(self.root, ['feature/service.py']), snapshot(sub, ['service.py']))

    def test_a10_design_session_cannot_return_as_independent_reviewer(self):
        original = lambda body: {'answer': 'choice', 'thread': 'design-author'}
        self.run_phase('design', launch=original)
        with self.assertRaises(sqlite3.IntegrityError):
            self.run_phase('review', launch=original)
        with self.assertRaises(Blocked):
            self.run_phase('recheck')

    def test_incomplete_or_duplicate_turn_is_not_accepted(self):
        events = [{'type': 'thread.started', 'thread_id': 'one'},
                  {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'OK'}},
                  {'type': 'turn.completed'}]
        self.assertEqual(cli_answer(events)[:2], ('one', 'OK'))
        for bad in [events[:-1], events*2, events + [{'type': 'error'}], events + [{'type': 'turn.failed'}]]:
            with self.assertRaises(Blocked):
                cli_answer(bad)

    def test_no_progress_after_new_brief_or_model_and_no_automatic_astra(self):
        config = json.dumps({'roles': {'reviewer': {'model': 'gpt-6.3-astra',
                             'instructions': 'read only', 'reasoning_effort': 'high'}}})
        with patch.object(architect_run, 'home', return_value=self.root), \
                patch.object(architect_run, 'launch_cli', self.launch), \
                patch.object(Path, 'read_text', return_value=config):
            args = (self.root, 'issue-7', 'review', ['service.py'])
            with self.assertRaisesRegex(Blocked, 'authorization'):
                architect_run.execute(*args, 'Review v1', authors=('author',))
            self.launch.assert_not_called()
            first = architect_run.execute(*args, 'Review v1', authors=('author',), allow_astra=True)
            self.assertEqual(first['phase'], 'review')
            for i in range(9):
                with self.assertRaisesRegex(Blocked, 'Already examined'):
                    architect_run.execute(self.root, 'issue-7', 'recheck', args[3],
                                          'another question ' + str(i), authors=('author',), allow_astra=True)
            self.assertEqual(self.launch.call_count, 1)

    def test_cli_has_no_resume_no_tools_no_delegation_and_no_automatic_retries(self):
        events = [{'type': 'thread.started', 'thread_id': 'single'},
                  {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'OK'}},
                  {'type': 'turn.completed'}]
        with patch.object(architect_run, 'home', return_value=self.root), \
                patch('architect_run.shutil.which', return_value='codex'), \
                patch('architect_run.subprocess.Popen') as spawn, \
                patch('architect_run.verify_runtime') as verify:
            proc = spawn.return_value
            proc.communicate.return_value = ('\n'.join(map(json.dumps, events)), '')
            proc.returncode = 0
            architect_run.launch_cli(self.root, 'review', 'gpt-6.1-sol', 'high')
            argv = spawn.call_args.args[0]
            for flag in ['read-only', 'never', 'agents.enabled=false', 'features.shell_tool=false',
                         'features.multi_agent=false', 'web_search="disabled"']:
                self.assertIn(flag, argv)
            self.assertNotIn('resume', argv)
            self.assertNotEqual(spawn.call_args.kwargs['stdin'], subprocess.PIPE)
            proc.communicate.assert_called_once_with(timeout=240)
            verify.assert_called_once_with('single', 'gpt-6.1-sol', 'high', 'OK', 'review')
            self.assertEqual(spawn.call_count, 1)

    def test_extra_attachment_alone_is_not_progress(self):
        self.run_phase('review')
        (self.root / 'other.txt').write_text('another timestamp')
        with self.assertRaisesRegex(Blocked, 'previously examined'):
            run_once(self.budget, 'recheck', self.root, ['other.txt', 'service.py'], self.launch)
        self.assertEqual(self.launch.call_count, 1)

    def test_regression_relaunch_with_new_tempdir_uses_stable_budget(self):
        with patch.object(architect_run, 'home', return_value=self.root), \
                patch.object(architect_run, 'launch_cli', self.launch):
            for i in range(2):
                test = self.root / str(i)
                test.mkdir()
                (test/'app.py').write_text('pass')
                def run():
                    return architect_run.execute(test, 'fixture', 'review', ['app.py'], 'review',
                                                 project_root=self.root, authors=('author',))
                if i:
                    with self.assertRaises(Blocked):
                        run()
                else:
                    run()
            self.assertEqual(self.launch.call_count, 1)

    def test_timeout_and_cancel_stop_children_without_retry(self):
        for exc in (subprocess.TimeoutExpired('cli', 240), KeyboardInterrupt()):
            with patch.object(architect_run, 'home', return_value=self.root), \
                    patch('architect_run.shutil.which', return_value='codex'), \
                    patch('architect_run.subprocess.Popen') as spawn, \
                    patch('architect_run.stop_process') as stop:
                spawn.return_value.communicate.side_effect = exc
                with self.assertRaises(type(exc)):
                    architect_run.launch_cli(self.root, 'short', 'sol', 'high')
                stop.assert_called_once_with(spawn.return_value)
                self.assertEqual(spawn.call_count, 1)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows CLI wrapper')
    def test_windows_wrapper_and_bounded_cleanup_failure(self):
        folder = self.root / 'root %x% & spaces'
        script = folder / 'node_modules/@openai/codex/bin/codex.js'
        script.parent.mkdir(parents=True)
        script.touch()
        with patch.object(architect_run, 'home', return_value=self.root), \
                patch('architect_run.shutil.which', side_effect=[str(folder/'codex.cmd'), 'node.exe']), \
                patch('architect_run.subprocess.Popen') as spawn:
            proc = spawn.return_value
            proc.communicate.return_value = ('', 'stopped')
            with self.assertRaises(Blocked):
                architect_run.launch_cli(folder, 'short', 'sol', 'high')
            self.assertEqual(spawn.call_args.args[0][:4], ['node.exe', str(script), '-C', str(folder)])
            proc.poll.return_value = None
            with patch('architect_run.subprocess.run', side_effect=subprocess.TimeoutExpired('taskkill', 8)):
                with self.assertRaisesRegex(Blocked, 'unconfirmed'):
                    architect_run.stop_process(proc)
            proc.wait.assert_called_once_with(timeout=5)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows CLI wrapper')
    def test_windows_native_exe_only_and_exited_parent(self):
        with patch.object(architect_run, 'home', return_value=self.root), \
                patch('architect_run.shutil.which', side_effect=[None, 'codex.exe']), \
                patch('architect_run.subprocess.Popen') as spawn:
            proc = spawn.return_value
            proc.communicate.return_value = ('', 'stopped')
            with self.assertRaises(Blocked):
                architect_run.launch_cli(self.root, 'short', 'sol', 'high')
            self.assertEqual(spawn.call_args.args[0][0], 'codex.exe')
            proc.poll.return_value = 0
            with self.assertRaisesRegex(Blocked, 'descendants'):
                architect_run.stop_process(proc)

    def test_runtime_compares_prompt_and_requires_final_answer(self):
        log = self.root / 'events.jsonl'
        with sqlite3.connect(self.root / 'state_0.sqlite') as old:
            old.execute('CREATE TABLE threads(id)')
            old.execute("INSERT INTO threads VALUES ('older')")
        old.close()
        with sqlite3.connect(self.root / 'state_1.sqlite') as db:
            db.execute('CREATE TABLE threads(id,rollout_path)')
            db.execute('INSERT INTO threads VALUES (?,?)', ('one', str(log)))
        db.close()
        events = [{'type':'session_meta','payload':{'id':'one'}},
                  {'type':'turn_context','payload':{'model':'sol','effort':'high'}},
                  {'type':'response_item','payload':{'role':'user','content':[{'type':'input_text','text':'question'}]}},
                  {'type':'response_item','payload':{'role':'assistant','phase':'final_answer','content':[{'text':'ok'}]}}]
        with patch.object(architect_run, 'home', return_value=self.root):
            log.write_text('\n'.join(map(json.dumps,events)))
            architect_run.verify_runtime('one','sol','high','ok','question')
            with self.assertRaisesRegex(Blocked, 'Brief'):
                architect_run.verify_runtime('one','sol','high','ok','changed')
            events[-1]['payload']['phase'] = 'commentary'
            log.write_text('\n'.join(map(json.dumps,events)))
            with self.assertRaisesRegex(Blocked, 'final answer'):
                architect_run.verify_runtime('one','sol','high','ok','question')

    def test_single_role_read_governs_regression_identity_and_actual_request(self):
        def settings(model):
            return json.dumps({'roles':{'reviewer':{'model':model,'instructions':'read only',
                                                      'reasoning_effort':'high'}}})
        with patch.object(architect_run, 'home', return_value=self.root), \
                patch.object(architect_run, 'launch_cli', self.launch), \
                patch.object(Path, 'read_text', side_effect=[settings('sol-a'),settings('sol-a'),
                                                               settings('sol-b')]) as reads:
            def execute():
                return architect_run.execute(self.root, 'role-regression', 'review', ['service.py'],
                                              'review', project_root=self.root, regression=True, authors=('author',))
            a = execute()
            with self.assertRaises(Blocked):
                execute()
            b = execute()
            self.assertNotEqual(a['task'], b['task'])
            self.assertEqual(reads.call_count, 3)
            self.assertEqual([call.args[2] for call in self.launch.call_args_list], ['sol-a','sol-b'])

    def test_large_windows_input_preserves_text_without_duplicate_cr(self):
        captured = []
        def capture(*args, **kwargs):
            captured.append(kwargs['stdin'].read())
            proc = Mock(returncode=1)
            proc.communicate.return_value = ('', 'stopped')
            return proc
        with patch.object(architect_run, 'home', return_value=self.root), \
                patch('architect_run.shutil.which', return_value='codex'), \
                patch('architect_run.subprocess.Popen', side_effect=capture):
            prompt = 'review\r\n\nProject files:\n' + 'x' * 90000
            with self.assertRaises(Blocked):
                architect_run.launch_cli(self.root, prompt, 'sol', 'high')
        self.assertEqual(captured, [prompt.replace('\r\n','\n').encode('utf-8')])


    def test_reviewer_uses_its_own_model_and_can_run_without_design(self):
        with patch.object(architect_run, 'home', return_value=self.root), \
                patch.object(architect_run, 'launch_cli', self.launch):
            args = (self.root, 'reviewer-only', 'review', ['service.py'], 'Review the diff')
            with self.assertRaisesRegex(Blocked, 'authors'):
                architect_run.execute(*args)
            self.launch.assert_not_called()
            result = architect_run.execute(*args, authors=('owner', 'worker'))
            self.assertEqual((result['role'], result['reviewTarget'], result['authors']),
                             ('reviewer', 'implementation', ['owner', 'worker']))
            self.assertTrue(self.launch.call_args.args[1].startswith('Workflow role: reviewer\nmode: independent-review'))
            self.assertEqual(self.launch.call_args.args[2:], ('gpt-6.2-sol', 'high'))

    def test_reviewer_cannot_return_a_declared_implementation_author(self):
        self.launch.side_effect = None
        self.launch.return_value = {'thread': 'Worker-Session', 'answer': 'OK'}
        with patch.object(architect_run, 'home', return_value=self.root), \
                patch.object(architect_run, 'launch_cli', self.launch):
            with self.assertRaisesRegex(Blocked, 'declared author'):
                architect_run.execute(self.root, 'issue', 'review', ['service.py'], 'Review',
                                      authors=('owner', 'worker-session'))
            with self.assertRaisesRegex(Blocked, 'failed'):
                architect_run.execute(self.root, 'ISSUE', 'review', ['service.py'], 'Another pass',
                                      authors=('owner',))
            self.assertEqual(self.launch.call_count, 1)

    def test_preimplementation_reviews_keep_a_slot_and_share_budget(self):
        self.run_phase('design')
        run_once(self.budget, 'review', self.root, ['service.py'], self.launch, review_target='design')
        self.file.write_text('changed design')
        run_once(self.budget, 'recheck', self.root, ['service.py'], self.launch, review_target='design')
        self.file.write_text('new design')
        reopened = Budget(self.db, 'project', 'ISSUE-7')
        with self.assertRaisesRegex(Blocked, 'final review slot'):
            run_once(reopened, 'recheck', self.root, ['service.py'], self.launch, review_target='design')
        # A distinct gate needs its own conclusion, even with the same evidence digest.
        self.file.write_text('changed design')
        self.run_phase('recheck', reopened)
        self.file.write_text('changed implementation')
        with self.assertRaisesRegex(Blocked, 'budget exhausted'):
            self.run_phase('recheck', reopened)
        self.assertEqual(self.launch.call_count, 4)

    def test_prior_version_budget_survives_database_migration(self):
        db = sqlite3.connect(self.db)
        try:
            db.execute("""CREATE TABLE calls(id INTEGER PRIMARY KEY, project TEXT NOT NULL,
                task TEXT NOT NULL, phase TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
                started TEXT DEFAULT CURRENT_TIMESTAMP, thread TEXT UNIQUE)""")
            db.execute("""INSERT INTO calls(project,task,phase,digest,state,thread)
                VALUES('project','issue-7','review',?,'returned','old-architect')""",
                (snapshot(self.root, ['service.py'])[0],))
            db.commit()
        finally:
            db.close()
        with self.assertRaisesRegex(Blocked, 'Already examined'):
            self.run_phase('review')
        self.file.write_text('new')
        with self.assertRaisesRegex(Blocked, 'lacks an input manifest'):
            self.run_phase('recheck')
        self.launch.assert_not_called()

    def test_changing_attachments_cannot_reopen_an_old_revision(self):
        self.run_phase('review')
        self.file.write_text('x = 2')
        self.run_phase('recheck')
        self.file.write_text('x = 1')
        (self.root / 'extra.txt').write_text('a later log')
        with self.assertRaisesRegex(Blocked, 'Extra files'):
            run_once(self.budget, 'recheck', self.root, ['service.py', 'extra.txt'], self.launch)
        self.assertEqual(self.launch.call_count, 2)
        self.file.write_text('x = 3')
        run_once(self.budget, 'recheck', self.root, ['service.py', 'extra.txt'], self.launch)
        self.assertEqual(self.launch.call_count, 3)


    def test_replaced_or_removed_supporting_log_cannot_reopen_a_reviewed_revision(self):
        log = self.root / 'log.txt'
        log.write_text('v1 log')
        run_once(self.budget, 'review', self.root, ['service.py'], self.launch, evidence=['log.txt'])
        self.file.write_text('x = 2')
        run_once(self.budget, 'recheck', self.root, ['service.py'], self.launch, evidence=['log.txt'])
        self.file.write_text('x = 1')
        log.write_text('different log')
        for attachments in (['log.txt'], []):
            with self.assertRaisesRegex(Blocked, 'Already examined'):
                run_once(self.budget, 'recheck', self.root, ['service.py'], self.launch, evidence=attachments)
        self.assertEqual(self.launch.call_count, 2)


    def test_task_record_id_is_stable_across_title_edits_and_rejects_aliases(self):
        ticket = self.root / 'task.md'
        ticket.write_text('# First title\nTask ID: ISSUE-7\n')
        self.assertEqual(architect_run.resolve_task(self.root, None, 'task.md'), ('ISSUE-7', 'task.md'))
        ticket.write_text('# Updated title\n工单编号：ISSUE-7\n', encoding='utf8')
        self.assertEqual(architect_run.resolve_task(self.root, 'issue-7', 'task.md'), ('ISSUE-7', 'task.md'))
        with self.assertRaisesRegex(Blocked, 'original task ID'):
            architect_run.resolve_task(self.root, 'issue-7-review2', 'task.md')
        self.assertEqual(architect_run.resolve_task(self.root, 'existing', None), ('existing', None))

    def test_existing_ticket_without_id_uses_its_project_path(self):
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        folder = self.root / 'spec'
        folder.mkdir()
        (folder / 'issue.md').write_text('# Existing title')
        self.assertEqual(architect_run.resolve_task(self.root, None, 'spec/issue.md'), ('local:spec/issue.md', 'spec/issue.md'))
        self.assertEqual(architect_run.resolve_task(folder, None, 'issue.md'), ('local:spec/issue.md', 'spec/issue.md'))
        with self.assertRaises((Blocked, OSError, ValueError)):
            architect_run.resolve_task(self.root, None, str(Path(__file__).resolve()))

    def test_other_task_cannot_review_same_material_using_a_different_log(self):
        self.run_phase('review')
        log = self.root / 'notes.txt'
        log.write_text('new log input')
        other = Budget(self.db, 'project', 'renamed-issue')
        self.file.write_bytes(b'x=1\r\n\r\n')
        with self.assertRaisesRegex(Blocked, 'Another task'):
            run_once(other, 'review', self.root, ['service.py'], self.launch, evidence=['notes.txt'])
        self.assertEqual(self.launch.call_count, 1)
        self.file.write_text('x=2')
        run_once(other, 'review', self.root, ['service.py'], self.launch, evidence=['notes.txt'])
        self.assertEqual(self.launch.call_count, 2)

    def test_cosmetic_python_edits_do_not_consume_a_recheck(self):
        self.run_phase('review')
        self.file.write_bytes(b'\r\nx=  1\r\n\r\n')
        with self.assertRaisesRegex(Blocked, 'Formatting alone'):
            self.run_phase('recheck')
        self.file.write_text('x = "1 "')
        self.run_phase('recheck')
        self.file.write_text('x = "1"')
        self.run_phase('recheck')
        self.assertEqual(self.launch.call_count, 3)

    def test_review_sends_only_selected_evidence_and_invalidates_modified_excerpt(self):
        log = self.root / 'checks.log'
        log.write_bytes(b'irrelevant line\nPASS for 100\n' + b'x' * 140_000)
        recipe = ['checks.log:2-2']
        digest, packet = snapshot(self.root, ['service.py'], evidence_lines=recipe)
        self.assertEqual(json.loads(packet)['checks.log#L2-L2'], 'PASS for 100\n')
        self.assertLess(len(packet), 100)
        for bad in ('checks.log:0-2','checks.log:2-1','checks.log:9-10','checks.log:1-3'):
            with self.assertRaises(Blocked):
                snapshot(self.root, ['service.py'], evidence_lines=[bad])
        def change(body):
            self.assertEqual(body, packet)
            log.write_text('irrelevant line\nFAIL for 100\n')
            return {'thread':'reviewer', 'answer':'complete'}
        with self.assertRaisesRegex(Blocked, 'inputs changed'):
            run_once(self.budget, 'review', self.root, ['service.py'], change, evidence_lines=recipe)


    def test_editing_record_id_with_changed_code_does_not_reset_budget(self):
        ticket = self.root / 'task.md'
        ticket.write_text('# Title\n**Task ID**: ISSUE-7\n')
        namespace = self.root
        with patch.object(architect_run, 'home', return_value=namespace), \
                patch.object(architect_run, 'launch_cli', self.launch):
            def execute(record, phase='review'):
                return architect_run.execute(self.root, None, phase, ['service.py'], 'Review',
                                              task_record=record, authors=('author',))
            original = execute('task.md')
            self.assertEqual(original['task'], 'issue-7')
            ticket.write_text('# Renamed\nTask ID: ISSUE-7-ALIAS\n')
            self.file.write_text('x = 2')
            with self.assertRaisesRegex(Blocked, 'bound to its original'):
                execute('task.md')
            ticket.write_text('# Renamed\nTask ID: ISSUE-7\n')
            ticket.rename(self.root/'moved.md')
            self.assertEqual(execute('moved.md', 'recheck')['task'], 'issue-7')
            self.assertEqual(self.launch.call_count, 2)


    def test_tracker_filename_slug_does_not_change_task_number(self):
        folder = self.root / '.scratch/feature/issues'
        folder.mkdir(parents=True)
        ticket = folder/'01-initial.md'
        ticket.write_text('# First title')
        first, _ = architect_run.resolve_task(self.root, None, str(ticket))
        moved = folder/'01-renamed.md'
        ticket.rename(moved)
        second, _ = architect_run.resolve_task(self.root, None, str(moved))
        self.assertEqual(first, 'local:.scratch/feature/issues/01')
        self.assertEqual(first, second)
        budget = Budget(self.db, 'project', first)
        reservation = budget.reserve('review', 'fixture')
        self.assertIsInstance(reservation, int)


    def test_task_record_path_with_spaces_still_has_a_usable_id(self):
        record = self.root/'work item.md'
        record.write_text('# Work item')
        task, origin = architect_run.resolve_task(self.root, None, str(record))
        self.assertEqual(origin, 'work item.md')
        self.assertTrue(task.startswith('local-sha256:'))
        Budget(self.db, 'project', task).reserve('design', 'fixture')
