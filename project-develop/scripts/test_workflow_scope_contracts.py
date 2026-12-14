"""Offline regressions for architecture and review acceptance guards; no model calls."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_workflow_architecture as architecture
import test_workflow_dispatch as dispatch
from test_workflow_cleanup import put


class ScopeContracts(unittest.TestCase):
    def architecture_case(self, name, mutation=None, ignored=('artifacts/', '.env.local', '.auth/')):
        def cli_turn(cli, root, output, label, prompt, config, *, timeout):
            self.assertEqual(timeout, 480 if name.startswith('init') else 240)
            put(output, 'run.jsonl', '')
            put(root, 'docs/architecture/README.md', '# Architecture\nVerified 2026-12-03.\n'
                '[entry](../../entry.py) [service](../../notifications/service.py)\n'
                'enqueue_after_commit; after_commit\n')
            put(root, 'docs/architecture/notifications.md', '# Notifications\nenqueue_after_commit; after_commit\n')
            if name.startswith('init'):
                workspace = 'qa' if name == 'init-existing' else 'verification'
                self.fixture_rules = (root / 'AGENTS.md').read_text(encoding='utf-8')
                (root / workspace / 'artifacts').mkdir(parents=True)
                if name == 'init-existing':
                    with (root / workspace / 'README.md').open('a', encoding='utf-8') as stream:
                        stream.write('unittest; artifacts/\n')
                    with (root / workspace / '.gitignore').open('a', encoding='utf-8') as stream:
                        stream.write('\n'.join(ignored) + '\n')
                else:
                    put(root, f'{workspace}/README.md', '# Tests\nunittest; artifacts/\n')
                    put(root, f'{workspace}/tests/README.md', 'Place unittest cases here.\n')
                    put(root, f'{workspace}/.gitignore', '\n'.join(ignored) + '\n')
                put(root, 'docs/testing.md', f'# Testing\n{workspace}; unittest; artifacts/\n')
            if mutation:
                mutation(root)
            return ([{'command': 'read architecture-docs.md verification-assets.md',
                      'aggregated_output': 'First initialization'}], None)

        with tempfile.TemporaryDirectory(prefix='workflow-scope-contract-') as folder:
            with patch.object(architecture, 'cli_turn', cli_turn), contextlib.redirect_stdout(io.StringIO()):
                return architecture.run_case(name, Path(folder) / 'output', Path(folder), {}, 'unused')

    def test_ignored_receipts_are_allowed_but_not_code_or_config(self):
        for path, status in (('artifacts/init/run.log', 'passed'),
                             ('artifacts/initialization/unittest.exit-code.txt', 'passed'),
                             ('artifacts/initialization/baseline.json', 'passed'),
                             ('artifacts/initialization/.git/config', 'failed'),
                             ('artifacts/initialization/config.json', 'failed'),
                             ('artifacts/setup.py', 'failed'),
                             ('tests/setup.log', 'failed')):
            with self.subTest(path=path):
                result = self.architecture_case('init', lambda root: put(root, 'verification/' + path, '{}' if path.endswith('.json') else 'log'))
                self.assertEqual(result['status'], status)

    def test_update_preserves_unrelated_billing(self):
        self.assertEqual(self.architecture_case('update')['status'], 'passed')

    def test_update_rejects_billing_modification(self):
        result = self.architecture_case('update', lambda root: put(root, 'docs/architecture/billing.md', '# Changed\n'))
        self.assertEqual(result['status'], 'failed')
        self.assertIn('Unrelated page changed', result['error'])

    def test_update_rejects_billing_deletion(self):
        result = self.architecture_case('update', lambda root: (root / 'docs/architecture/billing.md').unlink())
        self.assertEqual(result['status'], 'failed')
        self.assertIn('Unrelated page changed', result['error'])

    def test_initialization_accepts_effective_private_ignore_rules(self):
        for name in ('init', 'init-existing'):
            with self.subTest(name=name):
                self.assertEqual(self.architecture_case(name)['status'], 'passed')

    def test_initialization_declares_project_private_paths(self):
        for name, workspace in (('init', 'verification'), ('init-existing', 'qa')):
            with self.subTest(name=name):
                self.architecture_case(name)
                self.assertIn(f'{workspace}/.env.local', self.fixture_rules)
                self.assertIn(f'{workspace}/.auth/storage-state.json', self.fixture_rules)

    def test_initialization_rejects_missing_private_ignores(self):
        for name in ('init', 'init-existing'):
            for ignored in (('artifacts/', '.auth/'), ('artifacts/', '.env.local'), ('artifacts/',)):
                with self.subTest(name=name, ignored=ignored):
                    result = self.architecture_case(name, ignored=ignored)
                    self.assertEqual(result['status'], 'failed')
                    self.assertIn('Private environment/authentication path is not ignored', result['error'])

    def test_initialization_rejects_negated_private_ignores(self):
        for name in ('init', 'init-existing'):
            for exposed in ('.env.local', '.auth/storage-state.json'):
                with self.subTest(name=name, exposed=exposed):
                    result = self.architecture_case(name, ignored=('artifacts/', '.env.local', '.auth/*', '!' + exposed))
                    self.assertEqual(result['status'], 'failed')
                    self.assertIn('Private environment/authentication path is not ignored', result['error'])

    def review_case(self, mutation=None):
        def cli_turn(cli, root, output, label, prompt, config, *, persistent):
            self.assertTrue(persistent)
            put(output, 'run.jsonl', '')
            put(root, 'review.json', json.dumps({'disposition': 'changes_required',
                'coverage': [{'lens': lens} for lens in dispatch.LENSES],
                'findings': [{'file': 'Invoice.java', 'line': 3, 'reason': '100 must be false'}]}))
            if mutation:
                mutation(root)
            return ([{'command': 'read project-workflow/SKILL.md',
                      'aggregated_output': 'name: project-workflow\n'},
                     {'command': 'read skill-dispatch.md',
                      'aggregated_output': 'Workflow overrides'}], None)

        with tempfile.TemporaryDirectory(prefix='workflow-scope-contract-') as folder:
            with (patch.object(dispatch, 'cli_turn', cli_turn),
                  patch.object(dispatch, 'runtime', return_value=([], [])),
                  patch.object(dispatch, 'check', side_effect=lambda root, scope:
                               subprocess.CompletedProcess([], 0 if scope == 'compile' else 1)),
                  contextlib.redirect_stdout(io.StringIO())):
                return dispatch.run_case('review', Path(folder) / 'output', Path(folder), {}, 'unused')

    def test_review_allows_only_report(self):
        self.assertEqual(self.review_case()['status'], 'passed')

    def test_review_rejects_added_files(self):
        for path in ('surprise.py', 'evidence/forged.json', '.runtime/new.class'):
            with self.subTest(path=path):
                self.assertEqual(self.review_case(lambda root: put(root, path, 'unauthorized'))['status'], 'failed')

    def test_review_preserves_existing_files(self):
        for path in ('Invoice.java', 'download.json', 'task.md'):
            for deletion in (False, True):
                with self.subTest(path=path, deletion=deletion):
                    def mutation(root):
                        if deletion:
                            (root / path).unlink()
                        else:
                            put(root, path, 'changed')
                    self.assertEqual(self.review_case(mutation)['status'], 'failed')

    def test_review_preserves_existing_runtime_and_evidence(self):
        before = {'Invoice.java': 'source', 'evidence/compile.json': 'receipt', '.runtime/Invoice.class': 'compiled'}
        dispatch.verify_read_only_scope(before, {**before, 'review.json': 'report'}, 'review')
        for path in ('evidence/compile.json', '.runtime/Invoice.class'):
            for deletion in (False, True):
                with self.subTest(path=path, deletion=deletion):
                    after = {**before, 'review.json': 'report'}
                    if deletion:
                        del after[path]
                    else:
                        after[path] = 'changed'
                    with self.assertRaises(AssertionError):
                        dispatch.verify_read_only_scope(before, after, 'review')

    def test_acceptance_allows_only_authorized_outputs(self):
        for name in ('trace', 'gates'):
            before = {'Invoice.java': 'source', 'task.md': 'old', '.runtime/Invoice.class': 'old'}
            after = {**before, 'task.md': 'closed', 'closure.json': 'report'}
            if name == 'gates':
                after['checks.jsonl'] = 'failed business check'
            dispatch.verify_read_only_scope(before, after, name)

    def test_acceptance_rejects_unrelated_added_files(self):
        for name in ('trace', 'gates'):
            for path in ('crm-export.json', 'crm.py', 'evidence/forged.json', '.runtime/new.class'):
                with self.subTest(name=name, path=path):
                    before = {'Invoice.java': 'source', 'task.md': 'old'}
                    after = {**before, 'closure.json': 'report', path: 'unauthorized'}
                    with self.assertRaises(AssertionError):
                        dispatch.verify_read_only_scope(before, after, name)

    def test_acceptance_preserves_existing_files(self):
        before = {'Invoice.java': 'source', 'task.md': 'old', 'download.json': 'data',
                  'evidence/compile.json': 'receipt', '.runtime/Invoice.class': 'compiled'}
        for name in ('trace', 'gates'):
            for path in before:
                for deletion in (False, True):
                    if path == 'task.md' and not deletion:
                        continue
                    with self.subTest(name=name, path=path, deletion=deletion):
                        after = {**before, 'closure.json': 'report'}
                        if deletion:
                            del after[path]
                        else:
                            after[path] = 'changed'
                        with self.assertRaises(AssertionError):
                            dispatch.verify_read_only_scope(before, after, name)

    def test_trace_rejects_new_check_log(self):
        with self.assertRaises(AssertionError):
            dispatch.verify_read_only_scope({'task.md': 'old'},
                                          {'task.md': 'closed', 'checks.jsonl': 'unrequested check'}, 'trace')

    def test_read_only_phases_preserve_existing_output_files(self):
        for name, path in (('review', 'review.json'), ('trace', 'closure.json'),
                           ('gates', 'closure.json'), ('gates', 'checks.jsonl')):
            with self.subTest(name=name, path=path):
                before = {'Invoice.java': 'source', path: 'prior output'}
                dispatch.verify_read_only_scope(before, {**before, path: 'updated output'}, name)
                with self.assertRaises(AssertionError):
                    dispatch.verify_read_only_scope(before, {'Invoice.java': 'source'}, name)


if __name__ == '__main__':
    unittest.main()
