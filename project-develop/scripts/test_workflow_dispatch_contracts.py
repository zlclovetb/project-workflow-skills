"""Fast regressions for the real CLI workflow driver's evidence contracts."""
import copy
from pathlib import Path
import tempfile
import unittest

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


if __name__ == '__main__':
    unittest.main()
