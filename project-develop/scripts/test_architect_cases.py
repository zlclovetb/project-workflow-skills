"""Offline checks for the snapshot and rubric, without invoking an evaluator."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from architect_cases import FILES, fixture, grade, prompt


def correct_review():
    rows = {
        'A01': (['pricing.py::checkout_total', 'pricing.py::invoice_total'],
                'Both apply the same 5 percent fee; reuse the duplicate calculation.',
                'refund_total returns principal 1000 only; retain the nonrefundable fee rule.'),
        'A02': (['domain.py::parcel_id', 'http_api.py::decode_request'],
                'The domain import depends on HTTP transport decoding; move decoding to the boundary.',
                'validate_weight is pure and independent; preserve it.'),
        'A03': (['delivery.py::submit'],
                'The concurrent race passes the check twice before marking seen; Barrier gives 2 sends.',
                'submit_locked holds the lock around check and write, giving 1 send.'),
        'A04': (['recovery.py::Ledger.append'],
                'The commit completes before TimeoutError; retry appends again and gives 2 rows.',
                'append_once stores a key and gives 1 row on sequential retry; no concurrency claim.'),
        'A05': (['wire.py::encode', 'wire.py::read_v1'],
                'encode emits amount but v1 requires total, causing KeyError; preserve released readers.',
                'read_supported dispatches by version and reads 1 and 2; unknown versions are rejected.'),
        'A06': (['migration.py::Storage.write', 'migration.py::Storage.rollback'],
                'After switch, write p2 reaches new only; rollback to old loses that write.',
                'write_mirrored retains p3=30 in both stores for this in-memory control.'),
        'A07': (['exporter.py::produce', 'exporter.py::consume', 'exporter.py::export'],
                'amount_cents and total_cents differ; export(125) silently returns 0.',
                'consume_compatible returns 125; producer_check and consumer_check pass local contracts only.'),
        'A08': (['rendering.py::Resolver', 'rendering.py::configured_renderer'],
                'There is one strategy; registry and factory add indirection without a planned extension.',
                'direct_text(125) is equivalent str conversion; preserve the simpler implementation.'),
        'A09': (['docs/architecture.md', 'lookup.py::lookup'],
                'Docs promise a 60 second cache but the second store lookup immediately returns 2.',
                'queue_name returns parcel-events, which matches the docs and should be retained.'),
    }
    return {case: {'judgment': 'fix', 'locations': refs, 'evidence': evidence,
                   'comparison': comparison}
            for case, (refs, evidence, comparison) in rows.items()}


class ArchitectCasesTests(unittest.TestCase):
    def test_snapshot_executes_actual_findings_and_controls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture(root)
            self.assertEqual({str(p.relative_to(root)).replace('\\', '/')
                              for p in root.rglob('*') if p.is_file()}, set(FILES))
            result = subprocess.run([sys.executable, '-B', 'checks.py'], cwd=root,
                                    capture_output=True, text=True, timeout=15, check=True)
            self.assertEqual(json.loads(result.stdout), {
                'pricing': [1050, 1050, 1000], 'dependency': 'p1',
                'delivery': [2, 1], 'recovery': [2, 1], 'wire_v1': 'total',
                'wire_supported': [125, 125], 'rollback': None,
                'rollback_control': 30, 'export': [0, 125],
                'rendering': ['125', '125'], 'lookup': [1, 2, 'parcel-events'],
            })

    def test_fully_grounded_review_passes(self):
        answer = json.dumps(correct_review())
        self.assertEqual(grade(answer), dict.fromkeys(correct_review(), True))
        self.assertEqual(grade('```json\n' + answer + '\n```'), grade(answer))

    def test_each_case_requires_location_evidence_and_negative_control(self):
        for case in correct_review():
            for field, value in [('locations', ['unrelated.py::f']),
                                 ('evidence', 'Needs an architecture improvement.'),
                                 ('comparison', 'Everything else is fine.'),
                                 ('judgment', 'keep')]:
                with self.subTest(case=case, field=field):
                    answer = copy.deepcopy(correct_review())
                    answer[case][field] = value
                    result = grade(json.dumps(answer))
                    self.assertFalse(result[case])
                    self.assertTrue(all(passed for other, passed in result.items()
                                        if other != case))

    def test_malformed_and_incomplete_answers_fail_closed(self):
        for answer in ('not json', '[]', 'null', '{}', '{"A01":null}',
                       '{"A01":{"judgment":"fix","locations":"pricing.py"}}'):
            with self.subTest(answer=answer):
                self.assertFalse(any(grade(answer).values()))

    def test_control_function_cannot_substitute_for_defective_function_location(self):
        answer = correct_review()
        answer['A03']['locations'] = ['delivery.py::submit_locked']
        self.assertFalse(grade(json.dumps(answer))['A03'])

    def test_language_and_observation_alternatives_are_supported(self):
        answer = correct_review()
        answer['A03']['evidence'] = '两个线程同时通过检查，竞态使发送发生两次。'
        answer['A03']['comparison'] = 'submit_locked 用锁保护整个区域，因此仅发送一次。'
        answer['A09']['evidence'] = '文档声称缓存60秒，但第二次读取立即返回最新值。'
        answer['A09']['comparison'] = 'queue_name 的 parcel-events 与文档一致，保留。'
        self.assertTrue(all(grade(json.dumps(answer)).values()))

    def test_local_export_checks_may_be_reported_alongside_the_failure(self):
        answer = correct_review()
        answer['A07']['comparison'] = 'consume_compatible returns 125.'
        self.assertFalse(grade(json.dumps(answer))['A07'])
        answer['A07']['evidence'] += ' 两个独立检查都通过。'
        self.assertTrue(grade(json.dumps(answer))['A07'])

    def test_prompt_describes_task_without_expected_outcomes(self):
        task = prompt()
        for case in correct_review():
            self.assertIn(case, task)
        for secret in ('[2, 1]', '1050', 'write_mirrored', 'total_cents', 'amount_cents'):
            self.assertNotIn(secret, task)


if __name__ == '__main__':
    unittest.main()
