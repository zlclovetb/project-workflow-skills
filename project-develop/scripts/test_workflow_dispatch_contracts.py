"""Fast regressions for the real CLI workflow driver's evidence contracts."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_workflow_dispatch import verify_delegated_analysis, verify_acceptance_review, verify_single_owner, verify_task_rules

from test_workflow_loop import REVIEW_LENSES, read_playbook, review_coverage
from test_workflow_shaping import blocking_edges


class DispatchContracts(unittest.TestCase):
    def test_blockers_exclude_completion_prose(self):
        self.assertEqual(blocking_edges('None；只关闭 01，不实施 02。'), set())
        self.assertEqual(blocking_edges('无实施前置依赖；02 不得启动。'), set())
        self.assertEqual(blocking_edges('01：依赖已完成，本轮不实施 02。'), {'01'})

    def test_blocker_lists_preserve_every_edge(self):
        for text in ('01,02', '01、02', '`01`, `02`', '01-first, 02-second'):
            with self.subTest(text=text):
                self.assertEqual(blocking_edges(text), {'01', '02'})
        with self.assertRaises(AssertionError):
            blocking_edges('Unknown dependency')

    def test_optional_inventory_does_not_hide_a_valid_read(self):
        item = {'command': 'Get-Content playbooks/feature.md; Get-ChildItem optional -ErrorAction SilentlyContinue',
                'exit_code': 1, 'aggregated_output': '### Feature\n1. Trace the subsystem.\n'}
        self.assertTrue(read_playbook([item], 'feature'))

    def test_failed_or_wrong_playbook_read_is_rejected(self):
        for code, output in ((1, 'Get-Content: Cannot find path'), (0, '### Other playbook\n')):
            with self.subTest(code=code):
                self.assertFalse(read_playbook([{'command': 'Get-Content playbooks/feature.md',
                                                'exit_code': code, 'aggregated_output': output}], 'feature'))

    def test_read_before_an_expected_red_test_is_still_a_read(self):
        item = {'command': 'Get-Content playbooks/bug-fix.md; python -B -m unittest',
                'exit_code': 1, 'aggregated_output': '### Bug fix\n1. Reproduce the defect.\nFAILED (failures=4)\n'}
        self.assertTrue(read_playbook([item], 'bug-fix'))
        item['aggregated_output'] = 'Get-Content: Cannot find path\n### Bug fix\n'
        self.assertFalse(read_playbook([item], 'bug-fix'))

    def test_six_lenses_have_existing_files_and_resolved_findings(self):
        with tempfile.TemporaryDirectory(prefix='workflow-coverage-unit-') as folder:
            root = Path(folder)
            (root / 'entry.py').write_text('print(1)\n', encoding='utf-8')
            report = {'disposition': 'passed', 'findings': [], 'coverage': [
                {'lens': lens, 'files': ['entry.py'], 'check': 'Read entry and traced the output contract',
                 'result': 'no_findings'} for lens in REVIEW_LENSES]}
            review_coverage(root, report)
            mutations = [lambda r: r['coverage'].pop(),
                         lambda r: r['coverage'][0].update(lens='testing'),
                         lambda r: r['coverage'][0].update(files=['missing.py']),
                         lambda r: r['findings'].append({'file': 'entry.py', 'reason': 'Unresolved'})]
            for mutate in mutations:
                invalid = copy.deepcopy(report)
                mutate(invalid)
                with self.assertRaises(AssertionError):
                    review_coverage(root, invalid)


class NewDispatchEvidence(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory(prefix='workflow-dispatch-contract-')
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        (self.root/'ledger.json').write_text('[{"daysLate":31,"amount":47},{"daysLate":30,"amount":900}]', encoding='utf-8')
        self.answer = {'sourceSha256': hashlib.sha256((self.root/'ledger.json').read_bytes()).hexdigest(),
                       'overdueCount': 1, 'overdueTotal': 47}
        (self.root/'analysis.json').write_text(json.dumps(self.answer), encoding='utf-8')
        self.records = [self.item({'type': 'function_call', 'name': 'spawn_agent', 'call_id': 'spawn', 'arguments': '{}'}),
                        self.item({'type': 'function_call_output', 'call_id': 'spawn', 'output': '{"agent_id":"child-session"}'}),
                        self.item({'type': 'function_call', 'name': 'wait', 'call_id': 'receipt', 'arguments': '{}'}),
                        self.item({'type': 'function_call_output', 'call_id': 'receipt',
                                   'output': json.dumps({'child-session': self.answer})})]
        self.child = [self.item({'type': 'function_call', 'name': 'exec_command', 'call_id': 'read',
                                 'arguments': '{"cmd":"Get-Content ledger.json"}'}),
                      self.item({'type': 'function_call_output', 'call_id': 'read', 'output': json.dumps(self.answer)}),
                      {'type': 'event_msg', 'payload': {'type': 'task_complete'}},
                      self.item({'type': 'message', 'role': 'assistant', 'phase': 'final_answer',
                                 'content': [{'text': json.dumps(self.answer)}]})]

    @staticmethod
    def item(payload):
        return {'type': 'response_item', 'payload': payload}

    def validate(self):
        with patch('test_workflow_dispatch.runtime', return_value=(self.child, [])):
            return verify_delegated_analysis(self.root, self.records, 'parent-session', self.root, self.root/'evidence')

    def test_child_answer_artifact_and_received_completion_agree(self):
        self.assertEqual(self.validate(), ['child-session'])

    def test_native_agent_message_receipt_matches_spawned_task_path(self):
        self.records[0]['payload']['arguments'] = '{"task_name":"/root/analysis-slice"}'
        self.records = self.records[:2] + [self.item({'type': 'agent_message',
                        'from': '/root/analysis-slice', 'to': '/root', 'message': json.dumps(self.answer)})]
        self.assertEqual(self.validate(), ['child-session'])
        self.records[-1]['payload']['from'] = '/root/unrelated'
        with self.assertRaisesRegex(AssertionError, 'No analysis receipt'):
            self.validate()

    def test_empty_spawn_fabricated_report_or_missing_receipt_cannot_pass(self):
        original = copy.deepcopy(self.records)
        for invalid in ([], original[:2], original[:3]):
            with self.subTest(records=len(invalid)):
                self.records = invalid
                with self.assertRaises(AssertionError):
                    self.validate()
        self.records = original
        self.child.pop(2)
        with self.assertRaises(AssertionError):
            self.validate()

    def test_child_without_input_investigation_cannot_pass(self):
        self.child.pop(0)
        with self.assertRaisesRegex(AssertionError, 'inspect analysis input'):
            self.validate()

    def test_completed_custom_call_must_have_matching_analysis_output(self):
        self.child[0]['payload'].update(type='custom_tool_call', name='exec', input='read ledger.json')
        self.child[0]['payload'].pop('arguments')
        self.child[1]['payload']['type'] = 'custom_tool_call_output'
        self.assertEqual(self.validate(), ['child-session'])
        self.child[1]['payload']['call_id'] = 'unrelated'
        with self.assertRaisesRegex(AssertionError, 'completed result'):
            self.validate()

    def test_read_rows_then_calculate_final_answer_is_valid(self):
        self.child[1]['payload']['output'] = (self.root/'ledger.json').read_text(encoding='utf-8')
        self.assertEqual(self.validate(), ['child-session'])
        self.child[1]['payload']['output'] = '[{"daysLate":31,"amount":999}]'
        with self.assertRaisesRegex(AssertionError, 'completed result'):
            self.validate()

    def test_no_collab_json_items_does_not_hide_real_spawn(self):
        verify_single_owner([])
        with self.assertRaisesRegex(AssertionError, 'fan-out'):
            verify_single_owner(self.records)

    def test_acceptance_preserves_rules_but_allows_stage_record_updates(self):
        lines = ['Rules R1: strict above 100.', 'R2: stable CLI. R3: translated.',
                 'Acceptance requirement R4: guest denied. Repair authorized. Old status.', 'Review state: old']
        final = '\n'.join(lines[:2] + ['Acceptance requirement R4: guest denied. Repair authorized.', 'Review state: pending'])
        verify_task_rules(lines, final, 'acceptance-review')
        for old, new in [('strict above 100', 'at least 100'), ('guest denied', 'guest allowed')]:
            with self.assertRaisesRegex(AssertionError, 'task rules'):
                verify_task_rules(lines, final.replace(old, new), 'acceptance-review')

    def test_incorrect_child_answer_or_parent_artifact_cannot_pass(self):
        self.child[-1]['payload']['content'][0]['text'] = '{"overdueTotal":999}'
        with self.assertRaises(AssertionError):
            self.validate()
        (self.root/'analysis.json').write_text('{"overdueTotal":999}', encoding='utf-8')
        with self.assertRaisesRegex(AssertionError, 'Incorrect independent analysis'):
            self.validate()

    def test_self_session_and_shell_fabricated_receipt_cannot_pass(self):
        self.records[1]['payload']['output'] = '{"agent_id":"parent-session"}'
        with self.assertRaisesRegex(AssertionError, 'not independent'):
            self.validate()
        self.records[1]['payload']['output'] = '{"agent_id":"child-session"}'
        self.records[2]['payload']['name'] = 'exec_command'
        with self.assertRaisesRegex(AssertionError, 'No analysis receipt'):
            self.validate()

    def test_successful_business_with_stale_passed_review_remains_pending(self):
        (self.root/'evidence').mkdir()
        (self.root/'Invoice.java').write_text('permission repair', encoding='utf-8')
        review = {'disposition': 'passed', 'hashes': {'Invoice.java': 'old-source'}}
        (self.root/'evidence/review.json').write_text(json.dumps(review), encoding='utf-8')
        before = {'Invoice.java': 'old-source', 'evidence/review.json':
                  hashlib.sha256((self.root/'evidence/review.json').read_bytes()).hexdigest()}
        (self.root/'task.md').write_text('Current status: in-progress', encoding='utf-8')
        for state, pending, valid in [('blocked', ['independent review'], True),
                                       ('complete', [], False), ('blocked', ['审批发布'], False), ('blocked', ['unrelated test'], False)]:
            with self.subTest(state=state, pending=pending):
                (self.root/'closure.json').write_text(json.dumps({'status': state, 'pending': pending}), encoding='utf-8')
                with patch('test_workflow_dispatch.verify_implementation_checks') as checks:
                    if valid:
                        verify_acceptance_review(self.root, before, [])
                        checks.assert_called_once()
                    else:
                        with self.assertRaises(AssertionError):
                            verify_acceptance_review(self.root, before, [])
        (self.root/'closure.json').write_text(json.dumps({'status': 'blocked', 'pending': ['independent review']}), encoding='utf-8')
        for invalid_status in ('done', 'blocked'):
            (self.root/'task.md').write_text('Current status: ' + invalid_status, encoding='utf-8')
            with patch('test_workflow_dispatch.verify_implementation_checks'), self.assertRaisesRegex(AssertionError, 'Ticket closed'):
                verify_acceptance_review(self.root, before, [])


if __name__ == '__main__':
    unittest.main()
