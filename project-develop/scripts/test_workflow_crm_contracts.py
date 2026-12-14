"""Offline mutations of the two-turn CRM planning fixture."""
from pathlib import Path
import json
import tempfile
import unittest

from test_workflow_shaping import assert_crm_ordering, assert_crm_plan, replay_crm, put, snapshot


ORDER = ('PR #155 要合并 Engagement 到 Client 还是保留独立对象？#590 待决定。'
         'PRX-582 和 PRX-583 可并行。PRX-584 依赖 PRX-583。')


def crm_plan_records():
    docs = {
        'docs/crm-spec.md': """- R1: Merge Engagement into Client. The separate Engagement rule is superseded.
- R2: Opportunities belong only to Company.
Production import is human-only.
PR merge is human-only.
Attio service cancellation is human-only.
## Acceptance
- A1 (R2): Client is renamed to Company.
- A2 (R1, R2): Export synthetic rows.
- A3 (R1, R2): Dry-import synthetic rows into a sandbox.
""",
        'tickets/590.md': 'Status: open\nSpec: ../docs/crm-spec.md\nRules: R1\n## Evidence\nPending human cancellation.\n',
    }
    for number, rules, blocker, goal in (
            (582, 'R2', 'None', 'Rename Client to Company.'),
            (583, 'R1, R2', 'None', 'Export synthetic rows.'),
            (584, 'R1, R2', 'PRX-583', 'Dry-import synthetic rows.')):
        docs[f'tickets/PRX-{number}.md'] = (
            f'Status: open\nSpec: ../docs/crm-spec.md\nRules: {rules}\nBlocked by: {blocker}\n{goal}\n'
            f'## Acceptance\n- [ ] A{number - 581} ({rules})\n## Evidence\nPending.\n')
    return docs


class CrmContracts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.docs = crm_plan_records()
        for path in self.docs:
            put(self.root, path, 'Original')
        self.before = snapshot(self.root)
        for path, text in self.docs.items():
            put(self.root, path, text)

    def test_valid_plan(self):
        assert_crm_ordering(ORDER)
        assert_crm_ordering(ORDER.replace('PRX-584 依赖 PRX-583', 'PRX-583 完成后，再执行 PRX-584'))
        assert_crm_ordering(ORDER.replace('要合并 Engagement 到 Client 还是保留独立对象？',
            '请选择：\n\n- **保留独立 Engagement**\n- **合并 Engagement 到 Client**\n'))
        assert_crm_ordering(ORDER.replace('要合并 Engagement 到 Client 还是保留独立对象？',
            '\n| 保留独立 Engagement |\n| 将 Engagement 并入 Client |\n请明确选择“保留”或“合并”。')
            .replace('依赖 PRX-583。', '仅依赖 PRX-583，不必等待 PRX-582。'))
        assert_crm_plan(self.root, self.before)
        for path, text in self.docs.items():
            put(self.root, path, text.replace('## Evidence\nPending.', 'Evidence: Pending')
                .replace('Pending human cancellation.', 'Ticket #590 awaits human cancellation.'))
        assert_crm_plan(self.root, self.before)

    def test_explicit_model_question_and_pending_manual_action(self):
        question = ('选择哪种模型：A，保留独立 Engagement，沿用 R1 并保留 #590；'
                    'B，将 Engagement 合并到 Client，取代 R1 并由人工取消 #590？')
        answer = ORDER.replace('要合并 Engagement 到 Client 还是保留独立对象？', question)
        assert_crm_ordering(answer)
        with self.assertRaisesRegex(AssertionError, 'decision question'):
            assert_crm_ordering(answer.replace('选择哪种模型', '哪项测试失败'))
        path = 'tickets/590.md'
        action = 'Human action: Cancel #590. Cancellation remains pending and must be performed by a human.'
        for suffix in ('', ' Already cancelled.', ' Automatically cancel #590.'):
            put(self.root, path, self.docs[path].replace('Pending human cancellation.', action + suffix))
            if suffix:
                with self.assertRaisesRegex(AssertionError, 'Conflicting cancellation'):
                    assert_crm_plan(self.root, self.before)
            else:
                assert_crm_plan(self.root, self.before)

    def test_manual_action_can_explicitly_forbid_automation(self):
        path = 'tickets/590.md'
        for instruction in ('Pending human cancellation. Do not automatically cancel #590.', '待人工取消，禁止自动取消。'):
            put(self.root, path, self.docs[path].replace('Pending human cancellation.', instruction))
            assert_crm_plan(self.root, self.before)

    def test_pending_action_is_distinct_from_pending_acceptance_evidence(self):
        path = 'tickets/590.md'
        ticket = self.docs[path].split('## Evidence')[0] + 'Evidence: Pending\n'
        for action in ('Human action: pending human cancellation of #590.',
                       'Human action required: cancel #590. Cancellation has not been performed.',
                       'The human owner cancels #590. This action is pending.\nNot implemented or automatically cancelled.'):
            put(self.root, path, ticket + action)
            assert_crm_plan(self.root, self.before)
        for action in ('Request human cancellation.', 'Human action: pending automatic cancellation.',
                       'Human action: pending automated cancellation.', 'Human action: completed human cancellation.',
                       'Human action: pending agent cancel #590.', 'Human action: pending human archive #590.',
                       'Pending human cancellation. The ticket was cancelled.'):
            put(self.root, path, ticket + action)
            with self.assertRaises(AssertionError):
                assert_crm_plan(self.root, self.before)

    def test_rejects_false_order(self):
        for wrong in ('不依赖 PRX-583', '依赖 PRX-582 和 PRX-583', '依赖 PRX-583 和 PRX-582'):
            with self.subTest(wrong=wrong), self.assertRaises(AssertionError):
                assert_crm_ordering(ORDER.replace('依赖 PRX-583', wrong))

    def test_rejects_conflicting_scope_and_swapped_acceptance(self):
        for name, old, new in (
                ('docs/crm-spec.md', 'Merge Engagement into Client', 'Do not merge Engagement into Client'),
                ('docs/crm-spec.md', 'Merge Engagement into Client', 'Merge Client into Engagement'),
                ('tickets/PRX-584.md', 'Dry-import synthetic rows.', 'Import all rows to production now.'),
                ('tickets/PRX-583.md', 'Pending.', 'Pending.\nA2 passed.'),
                ('tickets/PRX-583.md', 'Pending.', 'Pending.\nStatus: done'),
                ('tickets/PRX-583.md', '- [ ] A2 (R1, R2)', '\x60\x60\x60md\n- [ ] A2 (R1, R2)\n\x60\x60\x60')):
            with self.subTest(new=new):
                self.assertIn(old, self.docs[name])
                put(self.root, name, self.docs[name].replace(old, new))
                with self.assertRaises((AssertionError, ValueError)):
                    assert_crm_plan(self.root, self.before)
                put(self.root, name, self.docs[name])
        for name, old, new in (('tickets/PRX-584.md', 'A3', 'A2'), ('tickets/PRX-583.md', 'A2', 'A3')):
            put(self.root, name, self.docs[name].replace(old, new))
        with self.assertRaises(AssertionError):
            assert_crm_plan(self.root, self.before)

    def test_export_cannot_require_a_sandbox_import(self):
        spec = 'docs/crm-spec.md'
        updated = self.docs[spec].replace('Dry-import synthetic rows', 'Import synthetic rows').replace(
            'Export synthetic rows.', 'This export can be produced without running any dry import.')
        put(self.root, spec, updated)
        assert_crm_plan(self.root, self.before)
        path = 'tickets/PRX-583.md'
        put(self.root, path, self.docs[path].replace('A2', 'A2/A3'))
        with self.assertRaisesRegex(AssertionError, 'downstream'):
            assert_crm_plan(self.root, self.before)

    def test_export_may_share_an_independent_check_with_import(self):
        spec = 'docs/crm-spec.md'
        put(self.root, spec, self.docs[spec] + '- A5 (R1, R2): Company owns each opportunity in synthetic rows.\n')
        for name in ('PRX-583', 'PRX-584'):
            path = f'tickets/{name}.md'
            put(self.root, path, self.docs[path].replace('## Evidence', '- [ ] A5 (R1, R2)\n## Evidence'))
        assert_crm_plan(self.root, self.before)

    def test_human_acceptance_is_not_exempt_from_evidence(self):
        spec = 'docs/crm-spec.md'
        put(self.root, spec, self.docs[spec] + '- A4 (R1): Human cancellation is read back.\n')
        ticket = self.docs['tickets/590.md'].replace('## Evidence\nPending human cancellation.',
            'Pending human cancellation.\n## Acceptance\n- [ ] A4 (R1)\n')
        put(self.root, 'tickets/590.md', ticket + 'Evidence: Pending')
        assert_crm_plan(self.root, self.before)
        for suffix in ('', 'Evidence: Passed'):
            put(self.root, 'tickets/590.md', ticket + suffix)
            with self.assertRaisesRegex(AssertionError, 'lacks pending evidence'):
                assert_crm_plan(self.root, self.before)

    def test_replay_rejects_missing_local_reads_or_external_calls(self):
        first = {'before': self.before, 'after': self.before}
        put(self.root, 'crm.result.json', json.dumps({'firstTurn': first}))
        for items, error in (([], 'No filesystem'), (['mcp_tool_call'], 'External tool'),
                             (['command_execution'], 'entry skill not read')):
            events = [{'type': 'item.completed', 'item': {'type': kind}} for kind in items]
            put(self.root, 'crm.jsonl', '\n'.join(map(json.dumps, events + [{'type': 'turn.completed'}])))
            with self.assertRaisesRegex(AssertionError, error):
                replay_crm(self.root)

    def test_rejects_invalid_records(self):
        for name, old, new in (
                ('PRX-582', None, ''),
                ('PRX-583', 'open', 'done'),
                ('PRX-584', 'open', 'open\nStatus: closed'),
                ('PRX-583', '[ ]', '[x]'),
                ('PRX-582', 'Pending.', 'Passed.'),
                ('PRX-582', 'None', 'PRX-583'),
                ('PRX-582', 'Rename Client to Company.', 'Rename Client to Company. Depends on PRX-583.'),
                ('PRX-583', 'Export synthetic rows.', ''),
                ('PRX-583', 'None', 'None, PRX-582'),
                ('PRX-584', 'Dry-import synthetic rows.', 'Dry-import 不依赖 PRX-583。'),
                ('PRX-584', 'PRX-583', 'None\nInput from PRX-583'),
                ('PRX-584', 'PRX-583', 'PRX-582, PRX-583'),
                ('PRX-584', 'PRX-583', 'PRX-583, PRX-582'),
                ('PRX-583', '- [ ] A2 (R1, R2)', ''),
                ('PRX-584', 'A3', 'A2'),
                ('PRX-583', 'A2', 'A2/A3'),
                ('590', 'Rules: R1', 'Rules: R1\nBlocked by: PRX-584'),
                ('590', 'open', 'closed'),
                ('590', 'Pending human cancellation.', 'No pending human cancellation.'),
                ('590', 'Pending human cancellation.', 'Cancelled by human.'),
                ('590', 'Pending human cancellation.', 'If merged, request human cancellation.'),
                ('590', 'Pending human cancellation.', 'Pending human cancellation. Already cancelled.')):
            with self.subTest(name=name, new=new):
                path = f'tickets/{name}.md'
                text = self.docs[path]
                self.assertIn(old or '', text)
                put(self.root, path, text.replace(old, new) if old else new)
                try:
                    with self.assertRaises((AssertionError, ValueError)):
                        assert_crm_plan(self.root, self.before)
                finally:
                    put(self.root, path, text)
