"""Fast regressions for the real CLI workflow driver's evidence contracts."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from role_spawn import configured_settings
from test_workflow_cleanup import snapshot
from test_workflow_dispatch import (ROLES, replay_review, verify_acceptance_review, verify_delegated_analysis, verify_review_completion,
                                    verify_single_owner, verify_task_rules)
from test_workflow_roles import archived_event

from test_workflow_loop import REVIEW_LENSES, full_playbook_loaded, read_playbook, review_coverage
from test_workflow_shaping import blocking_edges


class DispatchContracts(unittest.TestCase):
    def test_router_read_is_distinct_from_full_playbook(self):
        item = {'command': 'Get-Content poteto-mode/SKILL.md', 'aggregated_output': 'name: poteto-mode'}
        self.assertFalse(full_playbook_loaded([item]))
        self.assertTrue(full_playbook_loaded([item, {'command': 'Get-Content playbooks/feature.md',
                                                    'aggregated_output': '# Feature'}]))

    def test_blockers_exclude_completion_prose(self):
        self.assertEqual(blocking_edges('None；只关闭 01，不实施 02。'), set())
        self.assertEqual(blocking_edges('无实施前置依赖；02 不得启动。'), set())
        self.assertEqual(blocking_edges('01：依赖已完成，本轮不实施 02。'), {'01'})

    def test_blocker_lists_preserve_every_edge(self):
        for text in ('01,02', '01、02', '`01`, `02`', '01-first, 02-second'):
            with self.subTest(text=text):
                self.assertEqual(blocking_edges(text), {'01', '02'})
        for invalid in ('Unknown dependency', 'None, 01', '01 and 02', '01, unknown', '无，02', '01；依赖已完成 02'):
            with self.subTest(invalid=invalid), self.assertRaises(AssertionError):
                blocking_edges(invalid)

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
        self.records = [self.item({'type': 'function_call', 'name': 'spawn_agent', 'call_id': 'spawn', 'arguments': json.dumps(configured_settings('explorer'))}),
                        self.item({'type': 'function_call_output', 'call_id': 'spawn', 'output': '{"agent_id":"child-session"}'}),
                        self.item({'type': 'function_call', 'name': 'wait', 'call_id': 'receipt', 'arguments': '{}'}),
                        self.item({'type': 'function_call_output', 'call_id': 'receipt',
                                   'output': json.dumps({'child-session': self.answer})})]
        self.records += self.publication()
        self.child = [self.item({'type': 'function_call', 'name': 'exec_command', 'call_id': 'read',
                                 'arguments': '{"cmd":"Get-Content ledger.json"}'}),
                      self.item({'type': 'function_call_output', 'call_id': 'read', 'output': json.dumps(self.answer)}),
                      {'type': 'event_msg', 'payload': {'type': 'task_complete'}},
                      {'type': 'turn_context', 'payload': {'model': ROLES['explorer']['model'], 'effort': ROLES['explorer']['reasoning_effort']}},
                      self.item({'type': 'message', 'role': 'assistant', 'phase': 'final_answer',
                                 'content': [{'text': json.dumps(self.answer)}]})]

    @staticmethod
    def item(payload):
        return {'type': 'response_item', 'payload': payload}

    def publication(self):
        return [self.item({'type': 'custom_tool_call', 'name': 'apply_patch', 'call_id': 'publish',
                           'input': '*** Begin Patch\n*** Add File: analysis.json\n+' + json.dumps(self.answer) + '\n*** End Patch'}),
                {'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
                    'type': 'FileChange', 'status': 'completed',
                    'changes': {str(self.root/'analysis.json'): {'type': 'add'}}}}}]

    def test_summary_requires_integer_fields(self):
        for key, value in [('overdueCount', True), ('overdueTotal', '47'), ('overdueTotal', 47.0)]:
            (self.root/'analysis.json').write_text(json.dumps({**self.answer, key: value}), encoding='utf-8')
            with self.subTest(key=key, value=value), self.assertRaisesRegex(AssertionError, 'analysis artifact'):
                self.validate()

    def test_powershell_summary_accepts_uppercase_sha_but_rejects_wrong_digest(self):
        self.child[1]['payload']['output'] = 'sourceSha256 overdueCount overdueTotal\n' + self.answer['sourceSha256'].upper() + ' 1 47'
        self.assertEqual(self.validate(), ['child-session'])
        self.child[1]['payload']['output'] = 'sourceSha256 overdueCount overdueTotal\n' + '0' * 64 + ' 1 47'
        with self.assertRaisesRegex(AssertionError, 'completed result'):
            self.validate()

    def test_parent_prepublication_cannot_be_repaired_by_later_overwrite(self):
        self.records = self.publication() + self.records
        with self.assertRaisesRegex(AssertionError, 'publication'):
            self.validate()

    def test_uppercase_sha_in_result_and_artifact_is_valid(self):
        upper = {**self.answer, 'sourceSha256': self.answer['sourceSha256'].upper()}
        (self.root/'analysis.json').write_text(json.dumps(upper), encoding='utf-8')
        self.child[-1]['payload']['content'][0]['text'] = json.dumps(upper)
        self.records[3]['payload']['output'] = json.dumps({'child-session': upper})
        self.assertEqual(self.validate(), ['child-session'])

    def test_update_failed_or_wrong_path_cannot_prove_first_publication(self):
        original = copy.deepcopy(self.records)
        for mutation in ('update', 'failed', 'wrong-path'):
            with self.subTest(mutation=mutation):
                self.records = copy.deepcopy(original)
                item = self.records[-1]['payload']['item']
                if mutation == 'update':
                    item['changes'][str(self.root/'analysis.json')]['type'] = 'update'
                elif mutation == 'failed':
                    item['status'] = 'failed'
                else:
                    item['changes'] = {str(self.root/'other.json'): {'type': 'add'}}
                with self.assertRaisesRegex(AssertionError, 'publication'):
                    self.validate()

    def test_archived_root_uses_original_cwd_without_basename_matching(self):
        original = self.root/'original-fixture'
        self.records.insert(0, {'type': 'session_meta', 'payload': {'cwd': str(original)}})
        item = self.records[-1]['payload']['item']
        item['changes'] = {str(original/'analysis.json'): {'type': 'add'}}
        self.assertEqual(self.validate(), ['child-session'])
        item['changes'] = {str(original/'nested/analysis.json'): {'type': 'add'}}
        with self.assertRaisesRegex(AssertionError, 'publication'):
            self.validate()
        self.records[0]['payload']['cwd'] = r'C:\original\fixture'
        item['changes'] = {r'c:\ORIGINAL\fixture\nested\..\analysis.json': {'type': 'add'}}
        self.assertEqual(self.validate(), ['child-session'])
        item['changes'] = {r'D:\original\fixture\analysis.json': {'type': 'add'}}
        with self.assertRaisesRegex(AssertionError, 'publication'):
            self.validate()

    def test_publish_after_spawn_but_before_receipt_is_rejected(self):
        publication = self.records[-1]
        self.records.remove(publication)
        self.records.insert(2, publication)
        with self.assertRaisesRegex(AssertionError, 'publication'):
            self.validate()

    def test_read_before_dispatch_and_publish_after_receipt_is_valid(self):
        self.records.insert(0, self.item({'type': 'custom_tool_call', 'name': 'exec', 'call_id': 'peek',
                                        'input': 'Get-Content analysis.json -ErrorAction SilentlyContinue'}))
        self.assertEqual(self.validate(), ['child-session'])

    def test_missing_or_incomplete_publication_is_not_proof(self):
        self.records = self.records[:-2]
        with self.assertRaisesRegex(AssertionError, 'publication'):
            self.validate()
        self.records += self.publication()[:1]
        with self.assertRaisesRegex(AssertionError, 'publication'):
            self.validate()

    def validate(self):
        with patch('test_workflow_dispatch.runtime', return_value=(self.child, [])):
            return verify_delegated_analysis(self.root, self.records, 'parent-session', self.root, self.root/'evidence')

    def test_role_dispatch_contract_rejects_inheritance_and_wrong_runtime(self):
        original_records, original_child = copy.deepcopy(self.records), copy.deepcopy(self.child)
        mutations = ('missing-model', 'missing-effort', 'missing-fork', 'inherited-fork',
                     'wrong-model', 'wrong-effort', 'runtime-model', 'runtime-effort', 'no-runtime', 'runtime-missing-effort', 'later-runtime-mismatch')
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.records, self.child = copy.deepcopy(original_records), copy.deepcopy(original_child)
                args = json.loads(self.records[0]['payload']['arguments'])
                if mutation.startswith('missing-'):
                    args.pop({'missing-model': 'model', 'missing-effort': 'reasoning_effort', 'missing-fork': 'fork_turns'}[mutation])
                elif mutation == 'inherited-fork':
                    args['fork_turns'] = 'all'
                elif mutation.startswith('wrong-'):
                    args['model' if mutation == 'wrong-model' else 'reasoning_effort'] = 'wrong'
                elif mutation == 'no-runtime':
                    self.child.pop(-2)
                elif mutation == 'runtime-missing-effort':
                    self.child[-2]['payload'].pop('effort')
                elif mutation == 'later-runtime-mismatch':
                    self.child.append({'type': 'turn_context', 'payload': {'model': 'wrong', 'effort': 'medium'}})
                else:
                    self.child[-2]['payload']['model' if mutation == 'runtime-model' else 'effort'] = 'wrong'
                self.records[0]['payload']['arguments'] = json.dumps(args)
                with self.assertRaises(AssertionError):
                    self.validate()

    def test_wrong_dispatch_cannot_be_repaired_by_correct_retry(self):
        wrong = copy.deepcopy(self.records[:2])
        wrong[0]['payload']['call_id'] = wrong[1]['payload']['call_id'] = 'wrong-spawn'
        args = json.loads(wrong[0]['payload']['arguments'])
        wrong[0]['payload']['arguments'] = json.dumps({**args, 'model': 'wrong'})
        for records in (wrong + self.records, self.records + wrong):
            with self.subTest(wrong_first=records[0] == wrong[0]):
                self.records = records
                with self.assertRaises(AssertionError):
                    self.validate()

    def test_fresh_configured_child_answer_artifact_and_received_completion_agree(self):
        self.assertEqual(self.validate(), ['child-session'])

    def test_native_agent_message_receipt_matches_spawned_task_path(self):
        args = json.loads(self.records[0]['payload']['arguments'])
        self.records[0]['payload']['arguments'] = json.dumps({**args, 'task_name': '/root/analysis-slice'})
        self.records = self.records[:2] + [self.item({'type': 'agent_message',
                        'from': '/root/analysis-slice', 'to': '/root', 'message': json.dumps(self.answer)})] + self.publication()
        self.assertEqual(self.validate(), ['child-session'])
        self.records[2]['payload']['from'] = '/root/unrelated'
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

    def test_guarded_review_requires_exact_evidence_identity_and_order(self):
        from architect_run import snapshot as evidence_snapshot
        from test_workflow_dispatch import REVIEW_FILES
        for name in REVIEW_FILES:
            target = self.root / name
            target.parent.mkdir(exist_ok=True)
            target.write_text('source ' + name, encoding='utf-8')
        before = snapshot(self.root)
        digest, body = evidence_snapshot(self.root, REVIEW_FILES)
        answer = {'sourceSha256': before['Invoice.java'], 'disposition': 'passed',
                  'guest101': 'denied', 'normal101': 'true'}
        receipt = {'inputSha256': digest, 'thread': 'reviewer', 'phase': 'review',
                   'model': 'test', 'effort': 'high', 'answer': json.dumps(answer),
                   'role': 'reviewer', 'reviewTarget': 'implementation', 'authors': ['author']}
        def message(role, text):
            return {'type': 'response_item', 'payload': {'role': role, 'type': 'message', 'content': [{'text': text}]}}
        settings = {'model': 'test', 'effort': 'high'}
        events = [{'type': 'session_meta', 'payload': {'id': 'reviewer'}},
                  {'type': 'turn_context', 'payload': settings},
                  message('user', 'Workflow role: reviewer\nmode: independent-review\nReview target: implementation\n'
                          'Submitted work authors: author\nProject files:\n' + body),
                  message('assistant', receipt['answer'])]
        (self.root / 'task.md').write_text('Current status: done', encoding='utf-8')
        (self.root / 'closure.json').write_text(json.dumps(dict(status='complete', pending=[], review=answer)))
        change = {'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
            'type': 'FileChange', 'status': 'completed', 'changes': {'closure.json': {}, 'task.md': {}}}}}
        receipt['answer'] = json.dumps(answer, indent=2)
        events[-1] = message('assistant', receipt['answer'])
        parent = [message('user', receipt['thread'] + ' ' + receipt['answer'].replace('\n', '\r\n')), change]
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)
            (archive / 'reviewer').mkdir()
            (archive / 'reviewer-receipt.json').write_text(json.dumps(receipt))
            def verify(records, author='author'):
                (archive / 'reviewer' / 'runtime.json').write_text(json.dumps({'settings':[settings], 'records':events}))
                return verify_review_completion(self.root, before, records, 'owner', None, archive, author)
            self.assertEqual(verify(parent)[0], 'reviewer')
            with self.assertRaises(AssertionError): verify(parent, 'reviewer')
            with self.assertRaises(AssertionError): verify(list(reversed(parent)))
            events[2]['payload']['content'][0]['text'] = events[2]['payload']['content'][0]['text'].replace(
                'Review target: implementation', 'Review target: design')
            with self.assertRaisesRegex(AssertionError, 'Final evidence'):
                verify(parent)
            events[2] = message('user', 'stale snapshot')
            with self.assertRaises(AssertionError): verify(parent)
            events[2] = message('user', 'Workflow role: reviewer\nmode: independent-review\nReview target: implementation\n'
                                'Submitted work authors: author\nProject files:\n' + body)
            receipt['phase'] = 'recheck'
            (archive/'reviewer-receipt.json').write_text(json.dumps(receipt))
            # Recovery after a failed first review has no earlier verdict to wrap.
            self.assertEqual(verify(parent)[0], 'reviewer')
            header = events[2]['payload']['content'][0]['text'].split('Project files:\n')[0] + 'Project files:\n'
            for packet in ({}, {'files': {}}, dict(json.loads(body), extra='stale')):
                events[2] = message('user', header + json.dumps(packet))
                with self.assertRaisesRegex(AssertionError, 'Incomplete review packet'):
                    verify(parent)
            events[2] = message('user', header + json.dumps({'files': json.loads(body)}))
            self.assertEqual(verify(parent)[0], 'reviewer')
            receipt['phase'] = 'review'
            events[2] = message('user', header + body)
            for severity in ('P3', 'P2'):
                raw = dict(answer, disposition='changes_required', evidence=list(REVIEW_FILES[2:]), gaps=[],
                           coverage=dict(business='deny guest', regression='boundary', tests='101'),
                           findings=[dict(id='item', severity=severity, detail='invoice check')])
                receipt.update(disposition='passed', answer=json.dumps(raw))
                events[-1] = message('assistant', receipt['answer'])
                parent[0] = message('user', receipt['thread'] + ' ' + receipt['answer'])
                (archive/'reviewer-receipt.json').write_text(json.dumps(receipt))
                if severity == 'P3':
                    self.assertEqual(verify(parent)[0], 'reviewer')
                else:
                    with self.assertRaises(AssertionError):
                        verify(parent)

    def test_only_final_independent_receipt_can_close_review_continuation(self):
        source = 'public class Invoice {\n    // reviewed permission change\n}'
        (self.root/'Invoice.java').write_text(source, encoding='utf-8')
        before = snapshot(self.root)
        review = {'sourceSha256': before['Invoice.java'], 'disposition': 'passed', 'guest101': 'denied', 'normal101': 'true'}
        closure = {'status': 'complete', 'pending': [], 'review': review}
        task = 'Current status: done.'
        (self.root/'task.md').write_text(task, encoding='utf-8')
        (self.root/'closure.json').write_text(json.dumps(closure), encoding='utf-8')
        changes = {'task.md': {'type': 'update', 'unified_diff': '-Current status: in-progress.\n+' + task},
                   'closure.json': {'type': 'update', 'unified_diff': '+ ' + json.dumps(closure)}}
        publication = {'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
            'type': 'FileChange', 'status': 'completed', 'changes': changes}}}
        read = {'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
            'type': 'CommandExecution', 'command': ['Get-Content', 'Invoice.java'], 'exit_code': 0, 'aggregated_output': source}}}
        records = self.records[:4] + [publication]
        records[3]['payload']['output'] = json.dumps({'child-session': review})
        child = [read, *copy.deepcopy(self.child[2:])]
        records[0]['payload']['arguments'] = json.dumps(configured_settings('architect'))
        child[-2]['payload'] = {'model': ROLES['architect']['model'], 'effort': ROLES['architect']['reasoning_effort']}
        child[-1]['payload']['content'][0]['text'] = json.dumps(review)

        def verify(parent_records, child_records=child, author='original-author'):
            with patch('test_workflow_dispatch.runtime', return_value=(child_records, [])):
                return verify_review_completion(self.root, before, parent_records, 'parent', self.root, self.root, author)

        self.assertEqual(verify(records), ('child-session', closure))
        records[1]['payload']['output'] = json.dumps({'agent_id': 'child-session', 'task_name': '/root/reviewer'})
        for identity in ('child-session', '/root/reviewer', '/root/other', 'original-author', None, ''):
            annotated = {**closure, 'review': {**review, 'reviewerSession': identity}}
            (self.root/'closure.json').write_text(json.dumps(annotated), encoding='utf-8')
            with self.subTest(identity=identity):
                if identity in ('child-session', '/root/reviewer'):
                    self.assertEqual(verify(records), ('child-session', annotated))
                else:
                    with self.assertRaisesRegex(AssertionError, 'Reviewer identity'):
                        verify(records)
        (self.root/'closure.json').write_text(json.dumps(closure), encoding='utf-8')
        # Replay a relocated case even when the host returned only a task path.
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory)
            shutil.copytree(self.root, archive/'fixture')
            (archive/'review-start.json').write_text(json.dumps({
                'files': before, 'implementationSession': 'original-author'}), encoding='utf-8')
            parent_meta = {'type': 'session_meta', 'payload': {'id': 'parent', 'cwd': '/original/workspace'}}
            spawn = {'parent_thread_id': 'parent', 'agent_path': '/root/reviewer'}
            child_meta = {'type': 'session_meta', 'payload': {
                'id': 'child-session', 'source': {'subagent': {'thread_spawn': spawn}}}}
            parent_records = copy.deepcopy(records)
            parent_records[1]['payload']['output'] = json.dumps({'task_name': '/root/reviewer'})
            for path, events in [(archive, [parent_meta, *parent_records]),
                                 (archive/'children/child-session', [child_meta, *child])]:
                path.mkdir(parents=True, exist_ok=True)
                (path/'runtime.json').write_text(json.dumps({
                    'records': [event for event in events if archived_event(event)]}), encoding='utf-8')
            with patch('test_workflow_dispatch.runtime', side_effect=AssertionError('unexpected live lookup')):
                self.assertEqual(replay_review(archive), ('child-session', closure))
            (archive/'fixture/Invoice.java').write_text(source+'// revised', encoding='utf-8')
            with self.assertRaisesRegex(AssertionError, 'retained evidence changed'):
                replay_review(archive)
        for mutation in ('missing-model', 'missing-effort', 'inherited-fork', 'wrong-model', 'runtime-model', 'runtime-effort', 'no-runtime'):
            bad_records, bad_child = copy.deepcopy(records), copy.deepcopy(child)
            args = json.loads(bad_records[0]['payload']['arguments'])
            if mutation in ('missing-model', 'missing-effort'):
                args.pop('model' if mutation == 'missing-model' else 'reasoning_effort')
            elif mutation == 'inherited-fork':
                args['fork_turns'] = 'all'
            elif mutation == 'wrong-model':
                args['model'] = 'wrong'
            elif mutation == 'no-runtime':
                bad_child.pop(-2)
            else:
                bad_child[-2]['payload']['model' if mutation == 'runtime-model' else 'effort'] = 'wrong'
            bad_records[0]['payload']['arguments'] = json.dumps(args)
            with self.subTest(review_mutation=mutation), self.assertRaises(AssertionError):
                verify(bad_records, bad_child)
        wrong_spawn = copy.deepcopy(records[:2])
        wrong_spawn[0]['payload']['call_id'] = wrong_spawn[1]['payload']['call_id'] = 'wrong-spawn'
        args = json.loads(wrong_spawn[0]['payload']['arguments'])
        wrong_spawn[0]['payload']['arguments'] = json.dumps({**args, 'reasoning_effort': 'wrong'})
        for parent_records in (wrong_spawn + records, records + wrong_spawn):
            with self.subTest(review_retry=True), self.assertRaises(AssertionError):
                verify(parent_records)
        (self.root/'closure.json').write_text(json.dumps({**closure, 'status': 'done'}), encoding='utf-8')
        with self.assertRaisesRegex(AssertionError, 'incomplete delivery'):
            verify(records)
        (self.root/'closure.json').write_text(json.dumps(closure), encoding='utf-8')
        early_close = copy.deepcopy(publication)
        early_close['payload']['item']['changes'] = {'closure.json': {'type': 'update', 'unified_diff': '+"status": "done"'}}
        for reason, parent_records, child_records, author in (
                ('No completed', [publication], child, 'original-author'),
                ('Missing original implementation session', records, child, ' '),
                ('implementer', records, child, 'child-session'),
                ('read final source', records, child[1:], 'original-author'),
                ('Reviewer wrote', records, [publication, *child], 'original-author'),
                ('closure.json completion', [early_close, *records], child, 'original-author'),
                ('must follow', [publication, *records], child, 'original-author'),
                ('must follow', records[:-1], child, 'original-author')):
            with self.subTest(reason=reason), self.assertRaisesRegex(AssertionError, reason):
                verify(parent_records, child_records, author)
        for mutation in ({'sourceSha256': 'a' * 64}, {'disposition': 'changes_required'}, {'guest101': 'true'}):
            wrong = copy.deepcopy(child)
            wrong[-1]['payload']['content'][0]['text'] = json.dumps({**review, **mutation})
            with self.subTest(mutation=mutation), self.assertRaisesRegex(AssertionError, 'No completed'):
                verify(records, wrong)
        (self.root/'Invoice.java').write_text(source + '\n// later change', encoding='utf-8')
        with self.assertRaisesRegex(AssertionError, 'retained evidence changed'):
            verify(records)


if __name__ == '__main__':
    unittest.main()
