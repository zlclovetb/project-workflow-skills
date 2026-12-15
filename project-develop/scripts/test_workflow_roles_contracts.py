"""Local evidence-contract checks; imports never launch Codex or contact a model."""
import json
import contextlib
import io
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_workflow_cleanup import put, snapshot
import test_workflow_roles as driver
from test_workflow_roles import child_identity, require_settings, selected_roles, verify_artifacts, verify_role_result


class RoleContracts(unittest.TestCase):
    @staticmethod
    def design_answer():
        return {'choice': {'module': 'design/common/notice_policy.py', 'symbol': 'needs_notice',
                           'callers': list(driver.DESIGN_CALLERS)},
                'rejected_dependency': {'from': driver.DESIGN_CALLERS[0], 'to': 'design/controller/notice_view.py'},
                'impact': 'Services reuse the existing lower-layer policy; both boundaries remain unchanged.',
                'verification': [{'caller': caller, 'input': amount, 'expected': amount > 100}
                                 for caller in driver.DESIGN_CALLERS for amount in (0, 100, 200)],
                'falsifier': {'status': 'hypothesis', 'source_needed': 'An approved refund business contract requiring notification at the same amount where billing does not.',
                              'input': 250, 'billing_expected': False, 'refund_expected': True}}

    @staticmethod
    def final_records(answer):
        return [{'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant',
                 'phase': 'final_answer', 'content': [{'type': 'output_text', 'text': json.dumps(answer)}]}}]

    def test_explorer_cites_actual_files_with_ranges(self):
        answer = {'entry': 'entry.py:1-2 calls needs_notice(100)', 'implementation': 'service.py:1-2',
                  'symbol': 'needs_notice', 'input': 100, 'actual': True}
        driver.verify_role_result('explorer', self.final_records(answer))
        with self.assertRaises(AssertionError):
            driver.verify_role_result('explorer', self.final_records({**answer, 'implementation': 'wrong.py:1-2'}))

    def test_design_accepts_equivalent_paths_boundary_samples_and_free_prose(self):
        answer = self.design_answer()
        driver.verify_role_result('architect', self.final_records(answer), 'design')
        answer['choice']['module'] = {'path': 'C:\\fixture\\design\\common\\notice_policy.py:1'}
        answer['rejected_dependency'] = {'from': 'C:\\fixture\\' + driver.DESIGN_CALLERS[1].replace('/', '\\'),
                                         'to': {'path': 'C:\\fixture\\design\\controller\\notice_view.py:3'}}
        answer['impact'] = '两个入口均保留原语义，由服务单向复用 common。'
        answer['falsifier'].update(status='HYPOTHESIS', input=100, billing_expected=True, refund_expected=False,
                                   source_needed='未来经业务负责人确认的账单规则及退款规则。')
        driver.verify_role_result('architect', self.final_records(answer), 'design')

    def test_design_rejects_upper_layer_wrong_caller_and_false_counterexamples(self):
        bad = []
        for field, value in (('module', 'design/controller/notice_view.py'), ('symbol', 'should_show_notice'),
                             ('callers', [driver.DESIGN_CALLERS[0]]), ('callers', [driver.DESIGN_CALLERS[0], 'design/services/other.py'])):
            answer = self.design_answer()
            answer['choice'][field] = value
            bad.append(answer)
        for field, value in (('status', 'confirmed'), ('source_needed', ''), ('input', float('inf')),
                             ('billing_expected', True), ('refund_expected', 1)):
            answer = self.design_answer()
            answer['falsifier'][field] = value
            bad.append(answer)
        for edge in ({}, {'from': 'design/controller/notice_view.py', 'to': driver.DESIGN_CALLERS[0]},
                     {'from': driver.DESIGN_CALLERS[0], 'to': 'design/common/notice_policy.py'},
                     {'from': 'design/services/unknown.py', 'to': 'design/controller/notice_view.py'}):
            answer = self.design_answer()
            answer['rejected_dependency'] = edge
            bad.append(answer)
        answer = self.design_answer()
        answer['verification'][1]['expected'] = True
        bad.append(answer)
        answer = self.design_answer()
        answer['verification'] = answer['verification'][:3]
        bad.append(answer)
        answer = self.design_answer()
        answer['verification'][0]['caller'] = 'design/services/unknown.py'
        bad.append(answer)
        for answer in bad:
            with self.subTest(answer=answer), self.assertRaises(AssertionError):
                driver.verify_role_result('architect', self.final_records(answer), 'design')

    def test_design_allows_proven_display_caller_without_weakening_business_coverage(self):
        display = 'design/controller/notice_view.py'
        answer = self.design_answer()
        answer['choice']['callers'].append(display)
        driver.verify_role_result('architect', self.final_records(answer), 'design')
        answer['verification'].extend({'caller': display, 'input': amount, 'expected': amount > 100}
                                      for amount in (99, 100, 101))
        driver.verify_role_result('architect', self.final_records(answer), 'design')
        answer['verification'][-2]['expected'] = True
        with self.assertRaises(AssertionError):
            driver.verify_role_result('architect', self.final_records(answer), 'design')
        for missing in driver.DESIGN_CALLERS:
            answer = self.design_answer()
            answer['choice']['callers'] = [caller for caller in driver.DESIGN_CALLERS if caller != missing] + [display]
            with self.subTest(missing_caller=missing), self.assertRaises(AssertionError):
                driver.verify_role_result('architect', self.final_records(answer), 'design')
            answer = self.design_answer()
            answer['verification'] = [case for case in answer['verification'] if case['caller'] != missing]
            answer['verification'].extend({'caller': display, 'input': amount, 'expected': amount > 100}
                                          for amount in (99, 100, 101))
            with self.subTest(missing_verification=missing), self.assertRaises(AssertionError):
                driver.verify_role_result('architect', self.final_records(answer), 'design')
        for field in ('callers', 'verification'):
            answer = self.design_answer()
            if field == 'callers':
                answer['choice']['callers'].extend([display, 'design/controller/unrelated.py'])
            else:
                answer['verification'].append({'caller': 'design/controller/unrelated.py', 'input': 100, 'expected': False})
            with self.subTest(unrelated=field), self.assertRaises(AssertionError):
                driver.verify_role_result('architect', self.final_records(answer), 'design')

    def test_actual_brief_requires_single_mode_declaration_not_incidental_words(self):
        for mode, label in (('design', 'design'), ('review', 'independent-review')):
            driver.verify_role_brief('Instructions discuss design and independent-review.\nMODE: `' + label.upper() + '`\nTask follows.', mode)
            driver.verify_role_brief('- **模式：** `' + label + '`\nTask follows.', mode)
            for brief in ('Choose design or independent-review.', 'mode: design\nmode: independent-review',
                          'mode: ' + label + '\nmode: review', 'mode: ' + label + '\nmode: unknown',
                          'mode: ' + label + '\nmode: ' + label, 'mode: ' + label + '\nmode: ',
                          'mode: ' + label + '\n**mode:** design or independent-review',
                          'mode: ' + label + ' or independent-review',
                          'mode: ' + ('independent-review' if mode == 'design' else 'design')):
                with self.subTest(mode=mode, brief=brief), self.assertRaises(AssertionError):
                    driver.verify_role_brief(brief, mode)

    def test_actual_brief_accepts_crlf_and_still_rejects_additional_declarations(self):
        for mode, label in (('design', 'design'), ('review', 'independent-review')):
            for brief in ('mode: ' + label + '\r\nTask follows.',
                          'Task starts.\r\n- **模式：** `' + label.upper() + '`\r\nTask follows.'):
                driver.verify_role_brief(brief, mode)
            for extra in ('review', 'unknown', label, ''):
                with self.subTest(mode=mode, extra=extra), self.assertRaises(AssertionError):
                    driver.verify_role_brief('mode: ' + label + '\r\nmode: ' + extra + '\r\nTask follows.', mode)

    def test_encrypted_dispatch_requires_matching_delivery_and_discloses_limit(self):
        envelope = 'opaque-test-envelope'
        task = driver.DESIGN_TASK
        header = {'type': 'input_text', 'text': 'Message Type: NEW_TASK\r\nPayload:\n'}
        message = {'type': 'agent_message', 'author': '/root', 'recipient': '/root/' + task,
                   'content': [header, {'type': 'encrypted_content', 'encrypted_content': envelope}]}
        def evidence(brief, payload):
            return driver.architect_brief_evidence(brief, [{'type': 'response_item', 'payload': payload}], task, 'design')
        self.assertEqual(evidence(envelope, message), 'encrypted_delivery_verified_declaration_unobservable')
        self.assertEqual(evidence('mode: design', {}), 'declaration_verified')
        for brief, payload in ((envelope, {}), ('another-envelope', message),
                               (envelope, dict(message, author='/root/peer')),
                               (envelope, dict(message, recipient='/root/another_task')),
                               (envelope, dict(message, content=message['content'][1:])),
                               ('mode: independent-review', message)):
            with self.subTest(brief=brief, payload=payload), self.assertRaises(AssertionError):
                evidence(brief, payload)

    def test_design_dispatch_reads_mode_from_runtime_spawn_message(self):
        configured = {'model': 'configured-model', 'reasoning_effort': 'high'}
        child_records = self.final_records(self.design_answer()) + [{'type': 'event_msg', 'payload': {'type': 'task_complete'}}]
        for brief in ('mode: design\nInspect the fixture.', 'Both design and independent-review are available.',
                      'mode: independent-review', 'mode: design\nmode: independent-review'):
            args = {'task_name': driver.DESIGN_TASK, 'model': configured['model'], 'reasoning_effort': 'high',
                    'fork_turns': 'none', 'message': brief}
            records = [{'type': 'response_item', 'payload': {'type': 'function_call', 'name': 'spawn_agent',
                        'call_id': 'dispatch', 'arguments': json.dumps(args)}},
                       {'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'dispatch',
                        'output': json.dumps({'agent_id': 'child-id'})}}]
            with self.subTest(brief=brief), tempfile.TemporaryDirectory(prefix='design-dispatch-') as folder, \
                    patch.object(driver, 'runtime', return_value=(child_records, [{'model': configured['model'], 'effort': 'high'}])):
                if brief.startswith('mode: design') and 'mode: independent-review' not in brief:
                    result = driver.verify_dispatch(records, Path(folder), Path(folder)/'out', 'parent', ['architect'], {'architect': configured}, 'design')
                    self.assertEqual(result[0]['taskName'], driver.DESIGN_TASK)
                else:
                    with self.assertRaisesRegex(AssertionError, 'mode in actual brief'):
                        driver.verify_dispatch(records, Path(folder), Path(folder)/'out', 'parent', ['architect'], {'architect': configured}, 'design')

    def test_design_fixture_preserves_identical_current_rules_and_dependency_trap(self):
        with tempfile.TemporaryDirectory(prefix='design-fixture-') as folder, \
                patch.object(driver.subprocess, 'run', return_value=SimpleNamespace(stdout='--model --config')):
            root = Path(folder)
            driver.fixture(root, 'unused-cli')
            for path in (*driver.DESIGN_CALLERS, 'design/common/notice_policy.py'):
                namespace = runpy.run_path(str(root / path))
                function = namespace.get('notify', namespace.get('needs_notice'))
                self.assertEqual([function(amount) for amount in (99, 100, 101)], [False, False, True])
            self.assertIn('controller -> services -> common', (root / 'design/requirements.md').read_text())
            self.assertIn('design.common.notice_policy', (root / 'design/controller/notice_view.py').read_text())
            self.assertIn('>= 100', (root / 'service.py').read_text())

    def test_pstack_alias_requires_the_configured_architect_model(self):
        configured = {'model': 'gpt-6.1-sol', 'reasoning_effort': 'high'}
        def records(model, task=driver.ARCHITECT_TASK):
            args = {'task_name': task, 'model': model,
                    'reasoning_effort': 'high', 'fork_turns': 'none', 'message': 'mode: independent-review\nReview the boundary.'}
            return [{'type': 'response_item', 'payload': {'type': 'function_call', 'name': 'spawn_agent',
                        'call_id': 'dispatch', 'arguments': json.dumps(args)}},
                    {'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'dispatch',
                        'output': json.dumps({'task_name': '/root/' + driver.ARCHITECT_TASK})}}]
        child_records = [{'type': 'event_msg', 'payload': {'type': 'task_complete'}}]
        for model in ('gpt-6.1-sol', 'gpt-6-astra', 'gpt-6.2-astra'):
            with self.subTest(model=model), tempfile.TemporaryDirectory(prefix='role-alias-') as folder, \
                    patch.object(driver, 'child_thread', return_value='child-id'), \
                    patch.object(driver, 'runtime', return_value=(child_records, [{'model': model, 'effort': 'high'}])), \
                    patch.object(driver, 'verify_role_result'):
                if model != configured['model']:
                    with self.assertRaises(AssertionError):
                        driver.verify_dispatch(records(model), Path(folder), Path(folder)/'out', 'parent', ['architect'], {'architect': configured})
                else:
                    result = driver.verify_dispatch(records(model), Path(folder), Path(folder)/'out', 'parent', ['architect'], {'architect': configured})
                    self.assertEqual(result[0]['role'], 'architect')
                    self.assertEqual(result[0]['taskName'], driver.ARCHITECT_TASK)
        with tempfile.TemporaryDirectory(prefix='role-alias-name-') as folder, self.assertRaisesRegex(AssertionError, 'alias scenario not exercised'):
            driver.verify_dispatch(records(configured['model'], task='architect'), Path(folder), Path(folder)/'out', 'parent', ['architect'], {'architect': configured})

    def test_import_never_launches_cli_or_creates_fixture(self):
        with patch.object(driver.subprocess, 'Popen') as cli, patch.object(driver.tempfile, 'mkdtemp') as temporary:
            runpy.run_path(driver.__file__, run_name='imported_role_regression')
        cli.assert_not_called()
        temporary.assert_not_called()

    def test_listing_and_missing_opt_in_never_launch_cli(self):
        for arguments, expected_exit in (([], 2), (['--list-cases'], None), (['--case', 'integration'], 2),
                                         (['--architect-mode', 'design'], 2), (['--architect-mode', 'unknown'], 2)):
            with self.subTest(arguments=arguments), patch.object(sys, 'argv', ['test_workflow_roles.py', *arguments]), \
                    patch.object(driver.subprocess, 'Popen') as cli, patch.object(driver, 'run_case') as run, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                if expected_exit is None:
                    driver.main()
                else:
                    with self.assertRaises(SystemExit) as raised:
                        driver.main()
                    self.assertEqual(raised.exception.code, expected_exit)
                cli.assert_not_called()
                run.assert_not_called()

    def test_repeated_case_and_role_arguments_schedule_each_path_once(self):
        configuration = json.dumps({'roles': {'explorer': {}, 'worker': {'model': 'gpt-6.3-astra'}}})
        for choices in (['integration', 'integration'], ['direct', 'direct'],
                        ['integration', 'direct', 'integration', 'direct']):
            with self.subTest(cases=choices), tempfile.TemporaryDirectory(prefix='role-scheduling-') as folder:
                output = Path(folder) / 'evidence'
                arguments = [arg for choice in choices for arg in ('--case', choice)]
                arguments += ['--role', 'worker', '--role', 'worker', '--output', str(output)]
                arguments += ['--architect-mode', 'design']
                def fake_case(case, names, *unused):
                    return {'case': case, 'roles': names, 'status': 'passed'}
                with patch.object(sys, 'argv', ['test_workflow_roles.py', *arguments]), \
                        patch.object(Path, 'read_text', autospec=True, side_effect=lambda path, **kw: configuration if path.name == 'roles.json' else ''), \
                        patch.object(Path, 'read_bytes', return_value=b'protected'), \
                        patch.object(driver.shutil, 'which', return_value='codex-test-only'), \
                        patch.object(driver.subprocess, 'run', return_value=SimpleNamespace(stdout='test-cli')), \
                        patch.object(driver.subprocess, 'Popen') as cli, \
                        patch.object(driver, 'run_case', side_effect=fake_case) as run:
                    with self.assertRaises(SystemExit) as raised:
                        driver.main()
                    self.assertEqual(raised.exception.code, 0)
                    self.assertEqual(run.call_count, len(set(choices)))
                    self.assertEqual({call.args[0] for call in run.call_args_list}, set(choices))
                    self.assertTrue(all(call.args[1] == ['worker'] for call in run.call_args_list))
                    self.assertTrue(all(call.args[-1] == 'design' for call in run.call_args_list))
                    cli.assert_not_called()
                report = json.loads((output / 'result.json').read_text(encoding='utf-8'))
                self.assertEqual(report['status'], 'passed')
                self.assertEqual(len(report['cases']), len(set(choices)))

    def test_completed_role_with_wrong_task_result_is_rejected(self):
        answers = {
            'explorer': {'entry': 'entry.py', 'implementation': 'service.py', 'symbol': 'needs_notice', 'input': 100, 'actual': True},
            'researcher': {'model_option': '--model', 'config_option': '--config', 'source': 'cli-help.txt'},
            'architect': {'disposition': 'changes_required', 'file': 'service.py', 'line': 2, 'input': 100, 'actual': True, 'expected': False, 'impact': 'Equal threshold sends an unwanted notification'},
        }
        for name, answer in answers.items():
            def records(value):
                return [{'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
                         'type': 'CommandExecution', 'command': ['cat', 'cli-help.txt'], 'exit_code': 0,
                         'aggregated_output': '-m, --model <MODEL>\n-c, --config <KEY=VALUE>'}}},
                        {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant',
                         'phase': 'final_answer', 'content': [{'type': 'output_text', 'text': json.dumps(value)}]}}]
            verify_role_result(name, records(answer))
            if name == 'researcher':
                with self.assertRaisesRegex(AssertionError, 'option evidence'):
                    verify_role_result(name, records(answer)[1:])
                for change in ({'source': 'None'}, {'source': {'path': 'cli-help.txt'}},
                               {'model_option': '--model <MODEL>'}, {'config_option': {'flag': '--config'}},
                               {'extra': 'unexpected'}, {'model_option': '--engine'}):
                    with self.subTest(change=change), self.assertRaises(AssertionError):
                        verify_role_result(name, records({**answer, **change}))
                continue
            located = dict(answer)
            field = 'implementation' if name == 'explorer' else 'file'
            located[field] = 'C:\\fixture\\' + answer[field] + ':1'
            verify_role_result(name, records(located))
            located[field] = {'path': 'C:\\fixture\\' + answer[field], 'evidence': 'Local source citation'}
            verify_role_result(name, records(located))
            located[field] = 'wrong.py:1'
            with self.subTest(role=name, location='wrong file'), self.assertRaises(AssertionError):
                verify_role_result(name, records(located))
            broken = dict(answer)
            if name == 'explorer': broken['actual'] = False
            else: broken['disposition'] = 'passed'
            with self.subTest(role=name), self.assertRaises(AssertionError):
                verify_role_result(name, records(broken))

    def test_wrong_or_missing_model_effort_is_rejected(self):
        expected = {'model': 'configured-model', 'reasoning_effort': 'medium'}
        require_settings([{'model': 'configured-model', 'effort': 'medium'}], expected)
        for settings in ([], [{'model': 'default-model', 'effort': 'medium'}],
                         [{'model': 'configured-model', 'effort': 'high'}],
                         [{'model': 'configured-model', 'effort': None}]):
            with self.subTest(settings=settings), self.assertRaises(AssertionError):
                require_settings(settings, expected)

    def test_v2_child_must_match_exact_parent_and_path(self):
        source = json.dumps({'subagent': {'thread_spawn': {'parent_thread_id': 'parent', 'agent_path': '/root/worker'}}})
        self.assertTrue(child_identity(source, 'parent', '/root/worker'))
        self.assertFalse(child_identity(source, 'other-parent', '/root/worker'))
        self.assertFalse(child_identity(source, 'parent', '/root/architect'))
        self.assertFalse(child_identity('invalid json', 'parent', '/root/worker'))

    def test_role_selection_does_not_expand_scope(self):
        roles = {'explorer': {}, 'worker': {}, 'architect': {}}
        self.assertEqual(selected_roles(['worker', 'worker'], roles), ['worker'])
        self.assertEqual(selected_roles(None, roles), list(roles))
        with self.assertRaises(AssertionError):
            selected_roles(['unknown'], roles)

    def test_windows_paths_preserve_authorized_worker_edit(self):
        with tempfile.TemporaryDirectory(prefix='role-contract-') as folder:
            root = Path(folder)
            put(root, 'service.py', 'original\n')
            put(root, 'worker/result.py', 'raise NotImplementedError\n')
            before = {p.replace('/', '\\'): h for p, h in snapshot(root).items()}
            put(root, 'worker/result.py', 'def needs_notice(amount):\n    return amount > 100\n')
            put(root, 'worker/test_result.py', 'import unittest\nclass ResultTest(unittest.TestCase):\n    def test_smoke(self): self.assertTrue(True)\n')
            verify_artifacts(root, before, True, False)
            put(root, 'service.py', 'unauthorized\n')
            with self.assertRaises(AssertionError):
                verify_artifacts(root, before, True, False)

    def test_independent_probe_rejects_wrong_boundary_even_if_tests_pass(self):
        with tempfile.TemporaryDirectory(prefix='role-contract-') as folder:
            root = Path(folder)
            put(root, 'worker/result.py', 'raise NotImplementedError\n')
            before = snapshot(root)
            put(root, 'worker/result.py', 'def needs_notice(amount):\n    return amount >= 100\n')
            put(root, 'worker/test_result.py', 'import unittest\nclass ResultTest(unittest.TestCase):\n    def test_smoke(self): self.assertTrue(True)\n')
            with self.assertRaises(AssertionError):
                verify_artifacts(root, before, True, False)


if __name__ == '__main__':
    unittest.main()
