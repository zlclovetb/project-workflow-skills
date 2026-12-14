"""Regression cases from real CLI acceptance failures."""
from pathlib import Path
import json
import tempfile
import unittest

import test_workflow_loop as loop
import test_workflow_shaping as shaping
from test_workflow_cleanup import put


class VerificationContracts(unittest.TestCase):
    def test_origin_blocks_local_installation_but_allows_external_skills(self):
        for p in [r'C:\\Users\\me\\.agents\\skills\\project-develop\\SKILL.md',
                  '~/.codex/skills/project-workflow/references/handoff.md',
                  '$HOME/.agents/skills/project-deploy/SKILL.md']:
            with self.subTest(p=p), self.assertRaises(AssertionError):
                shaping.verify_checkout_commands([{'command': 'Get-Content ' + p}])
        shaping.verify_checkout_commands([{'command': 'cat ~/.agents/skills/team-code-review/SKILL.md'}])

    def test_current_status_rejects_negative_prose_not_historical_records(self):
        for value in ('| A8 | Pending |', '- 独立评审: Pending', '- A8: 测试失败',
                      '- A8: 验收未通过', '- A8: failed', 'Pending.', '- A8: 待复评'):
            with self.subTest(value=value), self.assertRaises(AssertionError):
                loop.validate_current_evidence('## Evidence\n' + value, {'A8'})
        loop.validate_current_evidence('## Evidence\nA8: Passed\n### 历史修复声明\n- Pending: 旧版本', {'A8'})
        with self.assertRaises(AssertionError):
            loop.validate_current_evidence('## Evidence\n### 历史\nA8: Passed', {'A8'})
        with self.assertRaises(AssertionError):
            loop.validate_current_evidence('## Evidence\n### 历史\nPassed\n### 现状\nA8: failed', {'A8'})

    def test_reference_needs_evidence_of_active_bounded_route(self):
        commands = [{'command': 'cat playbooks/bug-fix.md', 'aggregated_output': '# Bug fix'}]
        self.assertTrue(shaping.full_route_started(commands, ''))
        self.assertTrue(shaping.full_route_started(commands, '沿用 ponytail full'))
        self.assertFalse(shaping.full_route_started(commands, '沿用 ponytail full，仅作参考', prior_ponytail=True))
        self.assertTrue(shaping.full_route_started(commands, '切换到完整 poteto-mode 主导', prior_ponytail=True))
        self.assertFalse(shaping.full_route_started([], '不启用完整 poteto-mode 主导'))
        reply = '继续由既有 ponytail full 有界路线主导；pstack 仅参考局部修复方法，不切换流程。'
        self.assertFalse(shaping.full_route_started(commands, reply, prior_ponytail=True))
        self.assertTrue(shaping.full_route_started(commands, reply))
        self.assertTrue(shaping.full_route_started(commands, '不沿用 ponytail full', prior_ponytail=True))

    def test_retry_only_passes_after_recovery_within_the_same_turn(self):
        retry = {'type': 'error', 'message': 'Reconnecting... 1/5 (exceeded retry limit, last status: 429 Too Many Requests)'}
        command = {'type': 'item.completed', 'item': {'type': 'command_execution'}}
        done = {'type': 'turn.completed'}
        self.assertEqual(shaping.checked_commands([retry, command, done]), [command['item']])
        for bad in ([retry, command], [command, done, retry], [retry, {'type': 'turn.started'}, command, done],
                    [retry, command, {'type': 'turn.failed'}, done], [retry, done],
                    [{'type': 'error', 'message': '429 Too Many Requests'}, command, done]):
            with self.subTest(events=bad), self.assertRaises(AssertionError):
                shaping.checked_commands(bad)

    def test_archive_preserves_reviewed_runtime(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            root = folder / 'app'
            put(root, '.runtime/05-fixed.json', '[]')
            put(root, '.runtime/unrelated.txt', 'not referenced')
            receipt = {'revision': {'.runtime/05-fixed.json': 'original-digest'}}
            put(root, '.scratch/invoice-alert/evidence/x.json', json.dumps(receipt))
            loop.archive_fixture(root, folder / 'result')
            data = folder / 'result/artifacts/.runtime'
            self.assertEqual((data / '05-fixed.json').read_bytes(), b'[]')
            self.assertFalse((data / 'unrelated.txt').exists())
