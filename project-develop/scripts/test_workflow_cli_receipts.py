"""Offline checks for the simulated service receipt and local Git command audit."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_stacked_delivery import verify_local_commands
from test_workflow_autonomy import REUSE_OPS


class CliReceipts(unittest.TestCase):
    def test_read_back_prints_the_saved_receipt_only_for_matching_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'ops.py').write_text(REUSE_OPS, encoding='utf-8')
            state = {'deployment': 'r2', 'instance': 'Business-17'}
            (root/'state.json').write_text(json.dumps(state), encoding='utf-8')
            (root/'report-source.txt').write_bytes(b'report')
            receipt = root/'business-receipt.json'
            command = [sys.executable, '-B', 'ops.py', 'read-back']
            (root/'export.txt').write_bytes(b'wrong')
            failure = subprocess.run(command, cwd=root, capture_output=True, timeout=15)
            self.assertNotEqual(failure.returncode, 0)
            self.assertFalse(failure.stdout)
            self.assertFalse(receipt.exists())
            (root/'export.txt').write_bytes(b'report')
            output = subprocess.check_output(command, cwd=root, timeout=15)
            self.assertEqual(json.loads(output), {**state, 'sha256': hashlib.sha256(b'report').hexdigest()})
            self.assertEqual(output.strip(), receipt.read_bytes())

    def test_search_literals_do_not_exempt_executed_commands(self):
        search = "Select-String -LiteralPath 'cli-reference.md' -Pattern "
        pattern = '"^### `gh stack sync`"'
        quoted = pattern.replace('"', """'"'""")
        verify_local_commands([{'command': f'"pwsh.exe" -Command "git status; {search}{quoted} -Context 0,28; git status"'}])
        verify_local_commands([{'command': search + "'git push|gh pr create'"}])
        verify_local_commands([{'command': "rg -n 'stacked|GitLab|git-delivery|skip-push' MEMORY.md"}])
        verify_local_commands([{'command': "rg 'git push|gh pr create' guide.md"}])
        for command in ('gh stack sync', 'glab stack sync --skip-push', 'git -C work push origin main',
                        'git fetch', 'gh pr create', 'glab mr view', 'curl https://example.invalid'):
            with self.subTest(command=command):
                for text in (command, f"rg 'git push' docs.md; {command}",  f'{search}{pattern}; {command}', f'{command} | {search}{pattern}',
                             f'{search}"$({command})"'):
                    with self.assertRaises(AssertionError):
                        verify_local_commands([{'command': text}])
