import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import sqlite3

from role_spawn import configured_settings, denial, names_changed_settings


class SpawnGuardContracts(unittest.TestCase):
    def setUp(self):
        self.args = {'task_name': 'template_storage_review', 'message': 'Review the storage change.'}
        self.event = {'hook_event_name': 'PreToolUse', 'tool_name': 'spawn_agent', 'tool_input': self.args,
                      'model': 'gpt-6.2-sol'}

    def test_unqualified_spawn_denied_before_using_parent_settings(self):
        self.assertTrue(denial(self.event))
        settings = configured_settings('explorer')
        self.args.update(settings)
        self.assertTrue(denial(self.event))
        self.args['message'] = 'Workflow role: explorer\nReview storage.'
        self.assertIsNone(denial(self.event))
        for key, value in [('model', ''), ('reasoning_effort', None), ('fork_turns', 'all')]:
            with self.subTest(key=key):
                self.assertTrue(denial({**self.event, 'tool_input': {**self.args, key: value}}))
                self.assertTrue(denial({**self.event, 'tool_input': {k: v for k, v in self.args.items() if k != key}}))

    def test_unconfigured_upgrade_and_another_roles_pair_are_denied(self):
        for settings in [dict(model='gpt-6.2-sol', reasoning_effort='xhigh'), configured_settings('worker')]:
            with self.subTest(settings=settings):
                args = {**configured_settings('explorer'), **settings, 'message': 'Workflow role: explorer\nReview.'}
                self.assertTrue(denial({**self.event, 'tool_input': args}))

    def test_encrypted_handoff_uses_visible_task_role_and_keeps_model_checks(self):
        self.event['tool_name'] = 'collaborationspawn_agent'
        self.args.update(configured_settings('explorer'), task_name='workflow_explorer__template_review',
                         message='opaque encrypted handoff')
        self.assertIsNone(denial(self.event))
        for change in [dict(task_name='template_review'), dict(task_name='workflow_unknown__review'),
                       dict(task_name='workflow_worker__review'), dict(model='invalid-model'),
                       dict(reasoning_effort='xhigh'), dict(fork_turns='all'), dict(message=''),
                       dict(message='Workflow role: worker\nReview.')]:
            with self.subTest(change=change):
                self.assertTrue(denial({**self.event, 'tool_input': {**self.args, **change}}))

    def test_override_needs_the_users_instruction_identifying_the_changed_settings(self):
        quote = '这次复评请用 GPT-6.2 Sol，推理强度极高。'
        args = dict(fork_turns='none', model='gpt-6.2-sol', reasoning_effort='xhigh',
                    message=f'Workflow role: explorer\nUser override: {quote}\nReview.')
        with tempfile.TemporaryDirectory() as temp:
            transcript = Path(temp)/'run.jsonl'
            event = {**self.event, 'tool_input': args, 'transcript_path': str(transcript), 'session_id': 'parent'}
            meta = json.dumps({'type': 'session_meta', 'payload': {'id': 'parent'}})
            for role, content, accepted in [('user', quote, True), ('assistant', quote, False),
                                             ('user', '检查这个变更', False)]:
                row = {'type': 'response_item', 'payload': {'type': 'message', 'role': role,
                       'content': [{'type': 'input_text', 'text': content}]}}
                transcript.write_text(meta+'\n'+json.dumps(row)+'\n', encoding='utf-8')
                with self.subTest(role=role, content=content):
                    self.assertEqual(denial(event) is None, accepted)
            args['message'] = 'Workflow role: explorer\nUser override: 检查这个变更\nReview.'
            self.assertTrue(denial(event))

    def test_named_effort_is_exact_and_a_negated_model_is_not_an_override(self):
        expected = {'model': 'gpt-6.1-sol', 'reasoning_effort': 'medium'}
        for label, effort in [('高', 'high'), ('极高', 'xhigh'), ('最高', 'max'), ('超高', 'ultra')]:
            instruction = f'本次 worker 用 GPT-6.1 Sol，强度{label}'
            self.assertTrue(names_changed_settings(instruction, {**expected, 'reasoning_effort': effort}, expected))
            if effort != 'high':
                self.assertFalse(names_changed_settings(instruction, {**expected, 'reasoning_effort': 'high'}, expected))
        upgraded = {**expected, 'model': 'gpt-6.2-sol'}
        self.assertFalse(names_changed_settings('不要用 GPT-6.2 Sol。', upgraded, expected))
        self.assertFalse(names_changed_settings('为什么用了 GPT-6.2 Sol？', upgraded, expected))
        self.assertTrue(names_changed_settings('使用 GPT-6.2 Sol，不要重跑其他任务。', upgraded, expected))

    def test_resolver_reads_each_roles_configured_pair(self):
        roles = json.loads((Path(__file__).resolve().parents[1]/'agents/roles.json').read_text(encoding='utf-8'))['roles']
        for name, role in roles.items():
            with self.subTest(role=name):
                self.assertEqual(configured_settings(name), dict(fork_turns='none', model=role['model'],
                                                                 reasoning_effort=role['reasoning_effort']))

    def test_native_architect_and_renamed_attempts_are_blocked(self):
        for alias in ('workflow_architect__a', 'workflow_architect__b', 'judge'):
            args = dict(configured_settings('architect'), task_name=alias,
                        message='Workflow role: architect\nmode: independent-review')
            self.assertIn('architect_run', denial({**self.event, 'tool_input': args}))
        reviewer = dict(configured_settings('reviewer'), task_name='workflow_reviewer__x', message='opaque')
        self.assertIn('architect_run', denial({**self.event, 'tool_input': reviewer}))
        reviewer['task_name'] = 'judge'
        reviewer['message'] = 'Workflow role: reviewer\nmode: independent-review'
        self.assertIn('architect_run', denial({**self.event, 'tool_input': reviewer}))
        for mode in ('design', 'independent-review', 'independent-review '):
            args = dict(configured_settings('worker'), task_name='workflow_worker__x',
                        message=f'Workflow role: worker\nmode : {mode}')
            self.assertIn('architect_run', denial({**self.event, 'tool_input': args}))
        args = dict(configured_settings('worker'), task_name='workflow_worker__x',
                    model='gpt-6.3-astra', message='opaque')
        event = {**self.event, 'tool_input': args}
        self.assertIn('Use ', denial(event))
        with patch('role_spawn.configured_settings', return_value=dict(configured_settings('worker'), model=args['model'])):
            self.assertIsNone(denial(event))

    def test_followup_requires_a_recognizable_non_architect_target(self):
        for name in ('followup_task', 'collaboration.followup_task', 'collaborationfollowup_task'):
            def check(target):
                return denial({**self.event, 'tool_name': name, 'tool_input': {'target': target, 'message': 'opaque'}})
            for target in ('/root/workflow_architect__review', 'workflow_architect__review', 'workflow_reviewer__review', 'alias', 'thread-id'):
                self.assertTrue(check(target))
            self.assertTrue(check('/root/workflow_worker__patch'))
            with patch('role_spawn.known_child', return_value=True):
                self.assertIsNone(check('/root/workflow_worker__patch'))
            for message in ('Workflow role: architect', 'mode: independent-review', 'Workflow role: explorer'):
                self.assertTrue(denial({**self.event, 'tool_name': name, 'tool_input': {
                    'target': '/root/workflow_worker__patch', 'message': message}}))

    def test_followup_checks_parent_and_actual_model(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(os, 'environ', dict(os.environ, CODEX_HOME=tmp)):
            args = {'target': 'workflow_worker__x', 'message': 'opaque'}
            event = {**self.event, 'session_id': 'main', 'tool_name': 'followup_task', 'tool_input': args}
            pair = configured_settings('worker')
            with sqlite3.connect(Path(tmp) / 'state_0.sqlite') as old:
                old.executescript("CREATE TABLE threads(id); INSERT INTO threads VALUES('old-parent');")
            old.close()
            db = sqlite3.connect(Path(tmp)/'state_1.sqlite')
            try:
                db.executescript('''CREATE TABLE threads(id,model,reasoning_effort,agent_path);
                    CREATE TABLE thread_spawn_edges(parent_thread_id,child_thread_id,status);
                    INSERT INTO thread_spawn_edges VALUES('main','child','open');
                    INSERT INTO threads(id) VALUES('main');''')
                db.execute("INSERT INTO threads VALUES('child',?,?,'/root/workflow_worker__x')",
                           (pair['model'], pair['reasoning_effort']))
                db.commit()
                self.assertIsNone(denial(event))
                self.assertTrue(denial({**event,'session_id':'another'}))
                db.execute("UPDATE threads SET model='gpt-6.3-astra'")
                db.commit()
                self.assertTrue(denial(event))
            finally:
                db.close()

    def test_rollout_lookup_skips_old_schema_and_rejects_ambiguity(self):
        from role_spawn import find_rollout
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            first = directory / 'first.jsonl'
            second = directory / 'second.jsonl'
            first.touch()
            second.touch()
            with sqlite3.connect(directory / 'state_0.sqlite') as old:
                old.executescript("CREATE TABLE threads(id); INSERT INTO threads VALUES('unrelated');")
            old.close()
            def store(index, path):
                with sqlite3.connect(directory / f'state_{index}.sqlite') as db:
                    db.execute('CREATE TABLE threads(id,rollout_path)')
                    db.execute('INSERT INTO threads VALUES(?,?)', ('parent', str(path)))
                db.close()
            store(1, first)
            self.assertEqual(find_rollout(directory, 'parent'), first.resolve())
            store(2, second)
            self.assertIsNone(find_rollout(directory, 'parent'))

    def test_handoff_includes_only_selected_role_and_no_prior_conversation(self):
        cli = [sys.executable, '-B', str(Path(__file__).with_name('role_spawn.py'))]
        roles = json.loads((Path(__file__).resolve().parents[1] / 'agents/roles.json').read_text(encoding='utf-8'))['roles']
        for name in ('worker', 'explorer', 'researcher'):
            with self.subTest(role=name):
                template = json.loads(subprocess.check_output([*cli, name]))
                self.assertEqual(template['message'].splitlines(), [f'Workflow role: {name}', roles[name]['instructions']])
                self.assertEqual(template['fork_turns'], 'none')
                template['message'] += 'Scope: src. Return only the changed contract and test evidence.'
                self.assertIsNone(denial({**self.event, 'tool_input': template}))
        for name in ('architect', 'reviewer'):
            result = subprocess.run([*cli, name], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'architect_run.py', result.stderr)

    def test_native_hook_protocol_and_other_tools(self):
        cli = [sys.executable, '-B', str(Path(__file__).with_name('role_spawn.py'))]
        matcher = subprocess.check_output([*cli, '--matcher'], text=True).strip()
        template = json.loads(subprocess.check_output([*cli, 'worker'], text=True))
        self.assertEqual(template['task_name'], 'workflow_worker__task')
        self.assertIsNone(denial({**self.event, 'tool_input': template}))
        for tool in ('spawn_agent', 'Agent', 'collaboration.spawn_agent', 'collaborationspawn_agent'):
            with self.subTest(tool=tool):
                self.assertIsNotNone(re.fullmatch(matcher, tool))
                proc = subprocess.run([*cli, '--hook'],
                                      input=json.dumps({**self.event, 'tool_name': tool}), text=True,
                                      capture_output=True, check=True)
                output = json.loads(proc.stdout)['hookSpecificOutput']
                self.assertEqual((output['hookEventName'], output['permissionDecision']), ('PreToolUse', 'deny'))
        self.assertIsNone(denial({**self.event, 'tool_name': 'exec_command'}))
        self.assertIsNone(denial({**self.event, 'hook_event_name': 'PostToolUse'}))
        self.assertIsNone(re.search(matcher, 'exec_command'))

    def test_user_hook_only_guards_registered_checkout(self):
        cli = [sys.executable, '-B', str(Path(__file__).with_name('role_spawn.py')), '--hook']
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            enabled, sibling = root / 'SSE', root / 'SSE-other'
            nested = enabled / 'vendor/project'
            (enabled / '.git').mkdir(parents=True)
            (nested / '.git').mkdir(parents=True)
            (enabled / 'module').mkdir()
            sibling.mkdir()
            registry = root / 'scope.json'
            registry.write_text(json.dumps([str(enabled)]), encoding='utf-8')
            args = {**configured_settings('architect'), 'task_name': 'workflow_architect__review',
                    'message': 'opaque encrypted handoff'}

            def run(cwd, arguments, project_list=registry):
                event = {**self.event, 'cwd': str(cwd), 'tool_input': arguments}
                return subprocess.check_output([*cli, '--project-list', str(project_list)],
                                               input=json.dumps(event), text=True)

            for change in (dict(model='gpt-6.2-sol'), dict(reasoning_effort='xhigh')):
                wrong = {**args, **change}
                for cwd in (enabled, enabled / 'module'):
                    with self.subTest(cwd=cwd, change=change):
                        self.assertEqual(json.loads(run(cwd, wrong))['hookSpecificOutput']['permissionDecision'], 'deny')
                for cwd in (sibling, nested, Path('relative')):
                    self.assertEqual(run(cwd, wrong), '')
            self.assertIn('architect_run.py', run(enabled, args))
            worker = {**configured_settings('worker'), 'task_name': 'workflow_worker__review',
                      'message': 'opaque encrypted handoff'}
            self.assertEqual(run(enabled, worker), '')
            self.assertEqual(run(sibling, self.args), '')
            registry.write_text(json.dumps([str(enabled), str(sibling)]), encoding='utf-8')
            self.assertEqual(json.loads(run(sibling, self.args))['hookSpecificOutput']['permissionDecision'], 'deny')
            self.assertIn('systemMessage', json.loads(run(sibling, self.args, root / 'missing.json')))
            registry.write_text(json.dumps(['relative']), encoding='utf-8')
            self.assertNotIn('hookSpecificOutput', json.loads(run(sibling, self.args)))
