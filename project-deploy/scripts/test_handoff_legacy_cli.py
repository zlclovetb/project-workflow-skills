"""Frozen v1 inputs through the real CLI; only a loopback fixture Manager is used."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

import test_tomcat_deploy as fixture


FIXTURES = Path(__file__).with_name("fixtures")


class LegacyHandoffCLITests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.DeployTests("runTest")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = self.fixture.root
        self.cfg = self.fixture.cfg
        shutil.copyfile(FIXTURES / "v1-deployment.json", self.cfg)
        self.handoff = self.root / ".project-workflow" / "handoff.json"
        self.handoff.parent.mkdir()
        shutil.copyfile(FIXTURES / "v1-handoff.json", self.handoff)
        (self.handoff.parent / "tests.log").write_bytes(b"Frozen fixture: module tests passed.\n")
        (self.handoff.parent / "review.md").write_bytes(b"Frozen fixture: independent review passed.\n")
        self.fixture.war.write_bytes(b"fixture frozen v1 WAR\n")
        self.common = ["--config", str(self.cfg), "--environment", "test",
                       "--application", "app", "--handoff", str(self.handoff)]

    def files(self):
        return {str(p.relative_to(self.root)): p.read_bytes()
                for p in self.root.rglob("*") if p.is_file()}

    def run_cli(self, command, local=False):
        args = [sys.executable, "-B", str(fixture.SCRIPT), command, *self.common]
        env = os.environ.copy()
        if local:
            env.pop("TEST_MANAGER_USER", None)
            env.pop("TEST_MANAGER_PASS", None)
            # An attempted connection or write must fail even if it would otherwise be swallowed.
            guard = """
import os, runpy, sys
violations = []
def audit(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'subprocess.Popen',
                 'os.mkdir', 'os.remove', 'os.rename', 'os.rmdir'):
        violations.append(event)
        raise AssertionError('Local validation attempted ' + event)
    if event == 'open' and ((isinstance(args[1], str) and any(c in args[1] for c in 'wax+'))
                            or (isinstance(args[2], int) and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))):
        violations.append(event)
        raise AssertionError('Local validation attempted a write')
sys.addaudithook(audit)
sys.argv = sys.argv[1:]
try:
    runpy.run_path(sys.argv[0], run_name='__main__')
finally:
    if violations:
        raise AssertionError('Local validation side effects: ' + repr(violations))
"""
            args = [sys.executable, "-B", "-c", guard, *args[2:]]
        return subprocess.run(args, capture_output=True, text=True, timeout=10, env=env)

    def require_cluster(self):
        data = json.loads(self.cfg.read_text())
        data["environments"]["test"]["applications"]["app"]["requiredHandoffChecks"] = ["cluster"]
        self.cfg.write_text(json.dumps(data), encoding="utf-8")

    def test_frozen_v1_development_check_is_local_and_unchanged(self):
        before = self.files()
        result = self.run_cli("check-handoff", local=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.fixture.server.events, [])

    def test_frozen_v1_generates_real_plan_with_fixture_manager(self):
        # Only the ephemeral Manager address changes; v1 field names and handoff bytes stay frozen.
        self.cfg.write_text(self.cfg.read_text().replace("http://127.0.0.1:9", self.fixture.base), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-B", str(fixture.SCRIPT), "plan", *self.common,
             "--output", str(self.fixture.plan_path)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(self.fixture.plan_path.read_text())
        self.assertEqual(Path(plan["artifactSnapshot"]).read_bytes(), b"fixture frozen v1 WAR\n")
        self.assertEqual(plan["artifactSha256"], "1fddb27e55aaf707e3fdde0e6835b76e1c8f7565de2b3cca0aae8b8ea4aaf49b")
        self.assertEqual({x["name"] for x in plan["handoffEvidence"]}, {"module-tests", "independent-review"})
        self.assertEqual([event[:2] for event in self.fixture.server.events], [("GET", "/manager/text/list")])
        self.assertEqual(self.fixture.puts(), [])

    def test_frozen_v1_missing_project_cluster_blocks_both_clis_before_side_effects(self):
        self.require_cluster()
        before = self.files()
        checked = self.run_cli("check-handoff", local=True)
        planned = subprocess.run(
            [sys.executable, "-B", str(fixture.SCRIPT), "plan", *self.common,
             "--output", str(self.fixture.plan_path)], capture_output=True, text=True, timeout=10)
        for command, result in (("check-handoff", checked), ("plan", planned)):
            with self.subTest(command=command):
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("cluster", result.stderr)
        self.assertEqual(self.files(), before)
        self.assertFalse(self.fixture.plan_path.parent.exists())
        self.assertFalse(self.fixture.state.exists())
        self.assertEqual(self.fixture.server.events, [])


if __name__ == "__main__":
    unittest.main()
