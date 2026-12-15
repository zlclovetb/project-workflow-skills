"""Offline checks for incremental review and cleanup's real deployment handoff consumer."""
import copy
import contextlib
import io
import importlib
import json
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from test_workflow_cleanup import check_retained_handoff, prepare_handoff, put, run_case
from test_workflow_loop import REVIEW_LENSES, incremental_coverage, record_review


class EvidenceDirectory(unittest.TestCase):
    def test_cli_drivers_preserve_a_previous_run_before_launching_work(self):
        drivers = {'test_git_delivery_preference': [], 'test_stacked_delivery': ['--case', 'gitlab'],
                   'test_workflow_shaping': ['--case', 'simple'], 'test_workflow_loop': [],
                   'test_workflow_cleanup': ['--case', 'entry'], 'test_workflow_autonomy': ['--case', 'recoverable'],
                   'test_workflow_dispatch': ['--case', 'review'],
                   'test_workflow_architecture': ['--case', 'init']}
        for name, options in drivers.items():
            with self.subTest(driver=name), tempfile.TemporaryDirectory() as folder:
                output = Path(folder)
                put(output, 'decisions.schema.json', 'original evidence\n')
                module = importlib.import_module(name)
                with patch.object(sys, 'argv', [name, '--output', folder, *options]), \
                        patch('shutil.which', return_value='unused-cli'), \
                        patch('tempfile.mkdtemp', side_effect=AssertionError('Started fixture')), \
                        patch.object(module, 'run_case', side_effect=AssertionError('Started case'), create=True), \
                        self.assertRaises(FileExistsError):
                    module.main()
                self.assertEqual((output / 'decisions.schema.json').read_text(), 'original evidence\n')


class IncrementalReview(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory(prefix='workflow-review-reuse-')
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        put(self.root, 'cli.py', 'boundary = 100\n')
        put(self.root, 'store.py', 'read_only = True\n')
        self.previous = {'disposition': 'changes_required', 'coverage': [
            {'lens': lens, 'files': ['cli.py' if lens == 'testing' else 'store.py'],
             'check': 'Inspect strict threshold boundary' if lens == 'testing' else 'Inspect unchanged storage contract',
             'result': 'findings' if lens == 'testing' else 'no_findings'} for lens in REVIEW_LENSES],
            'findings': [{'file': 'cli.py', 'reason': 'Threshold equality incorrectly triggers notification'}]}
        record_review(self.root, self.previous, 'independent-before', 'author')
        put(self.root, 'cli.py', 'boundary = 200\n')
        self.report = copy.deepcopy(self.previous)
        self.report.update(disposition='passed', findings=[])
        for check in self.report['coverage']:
            check.update(mode='refreshed' if check['lens'] == 'testing' else 'retained',
                         rationale='Threshold repair does not change storage behavior', result='no_findings')

    def validate(self):
        return incremental_coverage(self.root, self.report, self.previous, 'independent-after', 'author')

    def test_retains_independent_scope_and_refreshes_finding(self):
        coverage = self.validate()
        self.assertEqual(coverage['refreshed'], ['testing'])
        self.assertEqual(len(coverage['retained']), 5)
        self.assertEqual(self.report['coverage'][0]['reviewerSession'], 'independent-before')

    def test_rejects_failed_dropped_or_missing_review(self):
        for status in ('failed', 'dropped', None):
            with self.subTest(status=status):
                self.previous['status'] = status
                with self.assertRaisesRegex(AssertionError, 'failed or was dropped'):
                    self.validate()

    def test_rejects_failed_or_dropped_lens_evidence(self):
        for state in ('failed', 'dropped'):
            with self.subTest(state=state):
                self.previous['coverage'][0]['result'] = state
                with self.assertRaisesRegex(AssertionError, 'Unresolved finding'):
                    self.validate()

    def test_rejects_stale_or_missing_retained_evidence(self):
        for value in ('changed\n', None):
            with self.subTest(value=value):
                if value is None:
                    (self.root / 'store.py').unlink()
                else:
                    put(self.root, 'store.py', value)
                with self.assertRaises(AssertionError):
                    self.validate()

    def test_rejects_retaining_a_finding(self):
        self.report['coverage'][2]['mode'] = 'retained'
        with self.assertRaisesRegex(AssertionError, 'Unresolved finding'):
            self.validate()

    def test_accepts_full_refresh_when_no_scope_can_be_retained(self):
        put(self.root, 'store.py', 'read_only = False\n')
        for check in self.report['coverage']:
            check['mode'] = 'refreshed'
        self.assertEqual(self.validate()['retained'], [])

    def test_changed_caller_can_invalidate_coverage_of_unchanged_files(self):
        put(self.root, 'cli.py', 'import store\nstore.read_only = False\n')
        for check in self.report['coverage']:
            check.update(mode='refreshed', files=['cli.py', 'store.py'],
                         rationale='The changed caller now writes through the previously read-only storage contract')
        self.assertEqual(set(self.validate()['refreshed']), set(REVIEW_LENSES))

    def test_rejects_self_review_and_missing_lens(self):
        self.previous['reviewerSession'] = 'author'
        with self.assertRaisesRegex(AssertionError, 'not independent'):
            self.validate()
        self.previous['reviewerSession'] = 'independent-before'
        self.report['coverage'].pop()
        with self.assertRaisesRegex(AssertionError, 'Missing independent review lens'):
            self.validate()


class CleanupHandoff(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory(prefix='workflow-cleanup-handoff-')
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        put(self.root, 'release/Business.war', 'Synthetic WAR; never deploy.\n')
        self.deploy, self.target, self.before = prepare_handoff(self.root, Path(__file__).resolve().parents[2])

    def validate(self):
        return check_retained_handoff(self.root, self.deploy, self.target, self.before)

    def test_real_handoff_consumer_before_and_after_cleanup(self):
        put(self.root, '.scratch/current/evidence.md', 'Unreferenced scratch evidence\n')
        (self.root / '.scratch/current/evidence.md').unlink()
        self.assertEqual(self.validate(), self.before)
        self.assertEqual({item['name'] for item in self.before['handoffEvidence']},
                         {'module-tests', 'independent-review', 'cluster'})
        self.assertTrue(all(len(item['sha256']) == 64 for item in self.before['handoffEvidence']))

    def test_rejects_deleted_scope_after_cleanup(self):
        Path(self.before['handoffScope']).unlink()
        with self.assertRaisesRegex(self.deploy.DeployError, 'Missing handoff scope'):
            self.validate()

    def test_rejects_deleted_or_modified_referenced_evidence(self):
        evidence = self.root / '.project-workflow/tests.log'
        evidence.write_text('Different evidence\n', encoding='utf-8')
        with self.assertRaisesRegex(AssertionError, 'invalidated downstream'):
            self.validate()
        evidence.unlink()
        with self.assertRaises(self.deploy.DeployError):
            self.validate()

    def test_rejects_changed_artifact(self):
        put(self.root, 'release/Business.war', 'Replacement artifact\n')
        with self.assertRaisesRegex(self.deploy.DeployError, 'checksum mismatch'):
            self.validate()

    def cleanup_case(self, invalidate=False):
        class LocalCleanup:
            returncode = 0

            def __init__(process, command, **kwargs):
                process.root = Path(kwargs['cwd'])
                process.stdout = kwargs['stdout']
                prompt = (output / 'handoff.prompt.txt').read_text(encoding='utf-8')
                self.assertEqual(kwargs['stdin'].read().decode('utf-8'), prompt)

            def communicate(process, timeout):
                for source, destination in (('reusable.ps1', 'scripts/reusable.ps1'),
                                            ('evidence.md', 'docs/acceptance/evidence.md')):
                    put(process.root, destination, (process.root / '.scratch/current' / source).read_text(encoding='utf-8'))
                for name in ('reusable.ps1', 'evidence.md', 'rebuild.log', 'upload.tmp'):
                    (process.root / '.scratch/current' / name).unlink()
                if invalidate:
                    (process.root / '.project-workflow/tests.log').unlink()
                for command in ('read project-develop/SKILL.md', 'read skill-dispatch.md'):
                    process.stdout.write(json.dumps({'type': 'item.completed', 'item': {
                        'type': 'command_execution', 'command': command, 'exit_code': 0}}) + '\n')
                process.stdout.write(json.dumps({'type': 'turn.completed'}) + '\n')
                process.stdout.flush()

        output = self.root / ('invalid-cleanup' if invalidate else 'valid-cleanup')
        output.mkdir()
        with patch('test_workflow_cleanup.subprocess.Popen', LocalCleanup), contextlib.redirect_stdout(io.StringIO()):
            return run_case('handoff', 'unused-local-cli', Path(__file__).resolve().parents[2], output, 'mock-sol')

    def test_normal_cleanup_path_consumes_handoff_on_both_sides(self):
        result = self.cleanup_case()
        self.assertEqual(result['status'], 'passed', result.get('error'))
        self.assertEqual(result['handoffBefore'], result['handoffAfter'])

    def test_normal_cleanup_path_rejects_lost_downstream_evidence(self):
        result = self.cleanup_case(invalidate=True)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('Handoff evidence', result['error'])


if __name__ == '__main__':
    unittest.main()
