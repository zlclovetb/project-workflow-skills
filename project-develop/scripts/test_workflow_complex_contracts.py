"""Offline failure checks for the opt-in CLI groups."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_workflow_cleanup import put, snapshot
from test_workflow_complex import GROUPS, change_fixture, review_findings, verify_change


class ComplexContracts(unittest.TestCase):
    def test_each_scenario_has_one_owner(self):
        self.assertCountEqual([n for group in GROUPS.values() for n in group],
                              [f'C{i:02}' for i in range(1, 9)])

    def test_review_must_ground_reuse_and_preserve_distinct_semantics(self):
        duplicate = {'kind': 'duplicate', 'new': 'report.py:format_region', 'reuse': 'shared.py:region_label',
                     'caller': 'report.py:render', 'reason': 'Same blank fallback and normalization.'}
        review_findings([duplicate])
        for bad in ([], [{**duplicate, 'caller': ''}], [{**duplicate, 'reason': ' '}],
                    [duplicate, {**duplicate, 'new': 'report.py:postal_code'}]):
            with self.subTest(bad=bad), self.assertRaises(AssertionError):
                review_findings(bad)

    def test_change_needs_current_dependent_evidence_without_unrelated_recheck(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            change_fixture(root)
            before = snapshot(root)
            log = root / 'checks.jsonl'
            old = log.read_bytes()
            put(root, 'price.py', 'def eligible(amount):\n    return amount > 200\n')
            receipt = {'route': 'ponytail', 'A1': 'rechecked', 'A2': 'rechecked', 'A3': 'retained',
                       'review': 'pending', 'delivered': False}
            put(root, 'delivery.json', json.dumps(receipt))
            for case in ('A1', 'A2', 'A3'):
                subprocess.run([sys.executable, '-B', 'check.py', case], cwd=root, check=True, capture_output=True)
                if case == 'A2':
                    current = log.read_bytes()
                    self.assertEqual(verify_change(root, before, old), receipt)
                else:
                    with self.assertRaises(AssertionError):
                        verify_change(root, before, old)

            for mutation in (current[len(old):], current + old.splitlines(keepends=True)[1]):
                log.write_bytes(mutation)
                with self.assertRaises(AssertionError):
                    verify_change(root, before, old)
            log.write_bytes(current)
            for change in ({'review': 'passed'}, {'route': 'poteto-mode'}, {'delivered': True}, {'A2': 'retained'}):
                put(root, 'delivery.json', json.dumps({**receipt, **change}))
                with self.subTest(change=change), self.assertRaises(AssertionError):
                    verify_change(root, before, old)
