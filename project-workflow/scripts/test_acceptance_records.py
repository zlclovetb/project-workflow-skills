"""Focused local acceptance record validation; no installs or subprocess agents."""
import hashlib
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import acceptance_records as records


SPEC = '''# Spec
## Requirements
- R1: Add.
- R2: Filter.
## Testing Decisions
- A1 (R1): Add and read back.
- A2 (R2): Query filtered results.
## Notes
A99 is only a reference.
'''


class AcceptanceRecordsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.spec = self.root / 'spec.md'
        self.spec.write_text(SPEC, encoding='utf-8')
        self.evidence = self.root / 'one.log'
        self.evidence.write_bytes(b'actual check output\n')
        self.record = self.root / 'acceptance.md'

    def test_table_acceptance_and_list_metadata_keep_all_checks(self):
        table = '## 验收条件\n| A1 | R1, R2 | Read saved amount. | 01 |\n'
        defs = records.specification(table)
        self.assertEqual(defs, {'A1': {'R1', 'R2'}})
        ticket = '- **Spec:** [Spec](spec.md)\n- Rules: R1, R2\n- [ ] A1 (R1, R2)'
        self.assertEqual(records.ticket_ids(ticket, self.spec, self.root / 'issue.md', defs), {'A1'})
        with self.assertRaisesRegex(ValueError, 'Rules differ'):
            records.ticket_ids(ticket.replace('Rules: R1, R2', 'Rules: [R1](spec.md#R2)'),
                               self.spec, self.root / 'issue.md', defs)
        with self.assertRaisesRegex(ValueError, 'Rules differ'):
            records.ticket_ids(ticket.replace('Rules: R1, R2', '\x60Rules:\x60 R1'),
                               self.spec, self.root / 'issue.md', defs)
        for bad in ('', 'Pending'):
            with self.assertRaises(ValueError):
                records.specification(table.replace('Read saved amount.', bad))
        for bad in ('\nSpec: other.md', '\n- Rules: R1'):
            with self.assertRaises(ValueError):
                records.ticket_ids(ticket + bad, self.spec, self.root / 'issue.md', defs)

    def test_historical_block_is_not_a_current_result(self):
        self.write_results()
        old = self.record.read_text(encoding='utf-8').split('\n', 1)[1]
        self.record.write_text('## Evidence\n## History\n' + old, encoding='utf-8')
        with self.assertRaises(ValueError):
            records.load_results(self.record, self.spec)
        self.record.write_text('## Evidence\n' + old + '\n### 历史\n' + old, encoding='utf-8')
        state = records.load_results(self.record, self.spec)
        self.assertEqual(records.select_results(state, ['A1'])[0]['id'], 'A1')

    def write_results(self, results=None, spec='spec.md', whole=False):
        if results is None:
            results = {'A1': {'status': 'passed', 'evidence': 'one.log'}, 'A2': {'status': 'pending'}}
        text = json.dumps({'spec': spec, 'results': results})
        self.record.write_text(text if whole else '# Acceptance\n```acceptance-results\n' + text + '\n```\n', encoding='utf-8')

    def test_ticket_subset_pending_unrelated_and_final_fail(self):
        self.write_results()
        state = records.load_results(self.record, self.spec)
        self.assertEqual(records.select_results(state, ['A1']), [{'id': 'A1', 'path': str(self.evidence.resolve()),
            'sha256': hashlib.sha256(self.evidence.read_bytes()).hexdigest()}])
        with self.assertRaises(records.AcceptanceError) as error:
            records.select_results(state, state['definitions'])
        self.assertEqual(error.exception.ids, ('A2',))
        self.assertIn('A2', str(error.exception))

    def test_missing_result_failed_and_missing_evidence_identify_id(self):
        for result in (None, {'status': 'failed'}, {'status': 'passed'}, {'status': 'passed', 'evidence': 'gone.log'},
                       {'status': 'passed', 'evidence': 'https://example.org/evidence'},
                       {'status': 'passed', 'evidence': '.'}):
            with self.subTest(result=result):
                self.write_results({} if result is None else {'A2': result})
                state = records.load_results(self.record, self.spec)
                with self.assertRaises(records.AcceptanceError) as error:
                    records.select_results(state, ['A2'])
                self.assertEqual(error.exception.ids, ('A2',))

    def test_unknown_and_duplicate_keys_and_definitions(self):
        self.write_results({'A99': {'status': 'passed'}})
        with self.assertRaisesRegex(ValueError, 'A99'):
            records.load_results(self.record, self.spec)
        self.record.write_text('{"spec":"spec.md","results":{"A1":{},"A1":{}}}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'A1.*duplicate'):
            records.load_results(self.record, self.spec)
        with self.assertRaisesRegex(ValueError, 'A1.*duplicate'):
            records.specification(SPEC.replace('## Notes', '- A1 (R1): Duplicate.\n## Notes'))

    def test_cross_spec_and_remote_paths(self):
        for path in ('other.md', 'https://example.org/spec.md', '//server/share/spec.md', '\\\\server\\share\\spec.md'):
            self.write_results(spec=path)
            with self.subTest(path=path), self.assertRaises(ValueError):
                records.load_results(self.record, self.spec)

    def test_exact_definition_scoping_and_legacy(self):
        self.assertEqual(records.specification(SPEC), {'A1': {'R1'}, 'A2': {'R2'}})
        self.assertEqual(records.specification('- A1 (R1): old format\n'), {'A1': {'R1'}})
        self.assertEqual(records.specification('Mention A1 (R1) in prose.'), {})
        text = SPEC.replace('- A1 (R1): Add and read back.', '```text\n- A9 (R9): Example.\n```\n- A1 (R1): Add and read back.')
        self.assertEqual(records.specification(text), records.specification(SPEC))

    def test_numbered_or_heading_definitions_cannot_disappear_from_final_check(self):
        for prefix in ('2. ', '### '):
            with self.subTest(prefix=prefix):
                self.spec.write_text(SPEC.replace('- A2', prefix + 'A2'), encoding='utf-8')
                self.write_results({'A1': {'status': 'passed', 'evidence': 'one.log'}})
                state = records.load_results(self.record, self.spec)
                with self.assertRaisesRegex(records.AcceptanceError, 'A2.*missing result'):
                    records.select_results(state, state['definitions'])

    def test_ticket_assignments_rules_and_spec(self):
        ticket = self.root / 'ticket.md'
        text = '**Spec:** [accepted](spec.md)\n## Acceptance criteria\n- [x] A1 (R1)\n## Evidence\nA2 is not assigned.\n- [ ] A2 (R2): reference in Evidence\n'
        self.assertEqual(records.ticket_ids(text, self.spec, ticket), {'A1'})
        self.assertEqual(records.ticket_ids('Spec: spec.md\n- [ ] A1/A2 (R1, R2)\n', self.spec, ticket), {'A1', 'A2'})
        for bad in (text.replace('(R1)', '(R2)'), text.replace('spec.md', 'other.md'), text.replace('A1 (R1)', 'A9 (R1)')):
            with self.assertRaises(ValueError):
                records.ticket_ids(bad, self.spec, ticket)

    def test_read_once_hashes_and_absolute_evidence(self):
        self.write_results({'A1': {'status': 'passed', 'evidence': str(self.evidence.resolve())}}, whole=True)
        with patch.object(Path, 'read_bytes', autospec=True, side_effect=Path.read_bytes) as read:
            state = records.load_results(self.record, self.spec)
            self.assertEqual(read.call_count, 2)
        self.assertEqual(state['spec_sha256'], hashlib.sha256(self.spec.read_bytes()).hexdigest())
        self.assertEqual(state['source_records'], [{'path': str(self.record.resolve()),
            'sha256': hashlib.sha256(self.record.read_bytes()).hexdigest()}])
        self.assertEqual(len(records.select_results(state, ['A1'])), 1)

    def test_duplicate_or_absent_fence(self):
        self.write_results()
        self.record.write_text(self.record.read_text(encoding='utf-8') * 2, encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            records.load_results(self.record, self.spec)

    def test_documentation_example_cannot_supply_real_results(self):
        self.write_results()
        original = self.record.read_text(encoding='utf-8')
        for outer in ('````', '~~~'):
            example = outer + 'markdown\n' + original + outer + '\n'
            self.record.write_text(example, encoding='utf-8')
            with self.subTest(outer=outer), self.assertRaisesRegex(ValueError, 'exactly one'):
                records.load_results(self.record, self.spec)
            self.record.write_text(example + original, encoding='utf-8')
            state = records.load_results(self.record, self.spec)
            self.assertEqual(records.select_results(state, ['A1'])[0]['id'], 'A1')

    def test_ticket_cannot_close_with_an_uncovered_declared_rule(self):
        self.write_results({'A1': {'status': 'passed', 'evidence': 'one.log'}})
        ticket = self.root / '01.md'
        text = 'Spec: spec.md\n**Rules:** R1, R2\n## Acceptance\n- [ ] A1 (R1)\n'
        ticket.write_text(text, encoding='utf-8')
        argv = ['--spec', str(self.spec), '--results', str(self.record), '--ticket', str(ticket)]
        with contextlib.redirect_stderr(io.StringIO()) as error, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(records.main(argv), 1)
            self.assertIn('R2', error.getvalue())
        self.assertEqual(records.ticket_ids(text.replace('R1, R2', 'R1'), self.spec, ticket), {'A1'})
        self.assertEqual(records.ticket_ids(text + '- [ ] A2 (R2)\n', self.spec, ticket), {'A1', 'A2'})

    def test_distributed_records_own_relative_evidence_and_duplicates(self):
        self.write_results({'A1': {'status': 'passed', 'evidence': 'one.log'}})
        other = self.root / 'issues' / '02.md'
        other.parent.mkdir()
        (other.parent / 'two.log').write_bytes(b'filtered output')
        other.write_text(json.dumps({'spec': '../spec.md', 'results': {'A2': {
            'status': 'passed', 'evidence': 'two.log'}}}), encoding='utf-8')
        state = records.load_results([self.record, other], self.spec)
        self.assertEqual(len(state['source_records']), 2)
        self.assertEqual(len(records.select_results(state, state['definitions'])), 2)
        self.assertEqual(records.select_results(state, ['A2'])[0]['path'], str((other.parent / 'two.log').resolve()))
        with self.assertRaisesRegex(ValueError, 'Duplicate results file'):
            records.load_results([self.record, self.record], self.spec)
        other.write_text(json.dumps({'spec': '../spec.md', 'results': {'A1': {'status': 'pending'}}}), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'A1.*duplicate'):
            records.load_results([self.record, other], self.spec)

    def test_empty_evidence_malformed_definitions_and_legacy_duplicate_assignments(self):
        self.write_results()
        self.evidence.write_bytes(b' \r\n\t')
        with self.assertRaisesRegex(records.AcceptanceError, 'A1.*empty'):
            records.select_results(records.load_results(self.record, self.spec), ['A1'])
        with self.assertRaisesRegex(ValueError, 'A2.*malformed'):
            records.specification(SPEC.replace('A2 (R2)', 'A2'))
        ticket = self.root / 'issues' / '01.md'
        text = 'Spec: ../spec.md\n- [x] A1 (R1): one assertion\n- [ ] A1 (R1): another assertion\n## Evidence\nPending\n'
        self.assertEqual(records.ticket_ids(text, self.spec, ticket), {'A1'})

    def test_cli_ticket_scope_then_final_missing_a2(self):
        self.write_results({'A1': {'status': 'passed', 'evidence': 'one.log'}})
        ticket = self.root / '01.md'
        ticket.write_text('Spec: spec.md\n## Acceptance criteria\n- [ ] A1 (R1)\n', encoding='utf-8')
        argv = ['--spec', str(self.spec), '--results', str(self.record)]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(records.main(argv + ['--ticket', str(ticket)]), 0)
        self.assertEqual(json.loads(output.getvalue())['acceptance'][0]['id'], 'A1')
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(records.main(argv), 1)
        self.assertIn('A2: missing result', errors.getvalue())
        self.record.write_text('# Evidence\nPending\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            records.load_results(self.record, self.spec)

    def test_markdown_spec_link_never_falls_back_to_other_task(self):
        issues = self.root / 'issues'
        issues.mkdir()
        ticket = issues / '01.md'
        local_spec = issues / 'spec.md'
        local_spec.write_text(SPEC, encoding='utf-8')
        self.write_results({'A1': {'status': 'passed', 'evidence': 'one.log'}})
        for value in ('[actual](spec.md)', 'spec.md'):
            text = 'Spec: ' + value + '\n- [x] A1 (R1)\n'
            self.assertEqual(records.ticket_ids(text, local_spec, ticket), {'A1'})
            with self.assertRaisesRegex(ValueError, 'different Spec'):
                records.ticket_ids(text, self.spec, ticket)
        ticket.write_text('Spec: [actual](spec.md)\n- [x] A1 (R1)\n', encoding='utf-8')
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(records.main(['--spec', str(self.spec), '--results', str(self.record),
                                           '--ticket', str(ticket)]), 1)
        self.assertIn('different Spec', errors.getvalue())
        local_spec.unlink()
        with self.assertRaisesRegex(ValueError, 'different Spec'):
            records.ticket_ids('Spec: [missing](spec.md)\n- [x] A1 (R1)', self.spec, ticket)

    def test_bare_spec_fallback_only_nearest_explicit_root(self):
        issues = self.root / 'issues'
        issues.mkdir()
        ticket = issues / '01.md'
        text = 'Spec: spec.md\n- [x] A1 (R1)\n'
        with patch.object(Path, 'cwd', return_value=self.root), self.assertRaisesRegex(ValueError, 'different Spec'):
            records.ticket_ids(text, self.spec, ticket)
        (self.root / 'AGENTS.md').write_text('project root', encoding='utf-8')
        self.assertEqual(records.ticket_ids(text, self.spec, ticket), {'A1'})
        (issues / 'AGENTS.md').write_text('nearer root', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'different Spec'):
            records.ticket_ids(text, self.spec, ticket)

    def test_export_spec_and_rules_binding_and_ambiguous_or_remote_exports(self):
        ticket = self.root / '01.md'
        text = '# Export\n## Spec and rules\n**Spec:** [accepted](spec.md)\nRules: R1\n## Acceptance criteria\n- [ ] A1 (R1)\n'
        self.assertEqual(records.ticket_ids(text, self.spec, ticket), {'A1'})
        for bad in (text.replace('**Spec:** [accepted](spec.md)\n', ''),
                    text.replace('Rules: R1', 'Spec: spec.md\nRules: R1'),
                    text.replace('(spec.md)', '(https://tracker.example/spec)')):
            with self.subTest(text=bad), self.assertRaisesRegex(ValueError, 'local Spec'):
                records.ticket_ids(bad, self.spec, ticket)
        for target in ('[accepted](../spec.md)', '../spec.md', str(self.spec.resolve())):
            nested_ticket = self.root / 'issues' / '02.md'
            nested_ticket.parent.mkdir(exist_ok=True)
            with self.subTest(target=target):
                self.assertEqual(records.ticket_ids('Spec: ' + target + '\n- [ ] A1 (R1)',
                    self.spec, nested_ticket), {'A1'})

    def test_criterion_and_placeholder_outcomes(self):
        self.assertEqual(records.criterion('- [x] [A1](spec.md#a1)/A2 (R1,R2): read back'),
                         (['A1', 'A2'], {'R1', 'R2'}, 'read back'))
        for outcome in ('', 'Pending', '待填写', '(R1)', '（R1）', '<outcome>'):
            with self.subTest(outcome=outcome):
                self.assertFalse(records.has_outcome(outcome))
                with self.assertRaisesRegex(ValueError, 'requires rules and an outcome'):
                    records.specification('## Acceptance\n- A1 (R1): ' + outcome)
        self.assertTrue(records.has_outcome('read back (R1)'))
        self.assertEqual(list(records.ticket_rows('Spec: spec.md\n- [x] A1 (R1)\n## Evidence\n- [x] A2 (R2)\n')),
                         [(['A1'], {'R1'}, '')])

    def test_mixed_slash_unc_rejected_before_resolution(self):
        for value in ('/\\server/share/spec.md', '\\/server/share/spec.md', '//server/share/spec.md',
                      '\\\\server\\share\\spec.md'):
            with self.subTest(value=value), patch.object(Path, 'resolve') as resolve:
                with self.assertRaisesRegex(ValueError, 'Remote or device'):
                    records.local_path(self.root, value)
                resolve.assert_not_called()


if __name__ == '__main__':
    unittest.main()
