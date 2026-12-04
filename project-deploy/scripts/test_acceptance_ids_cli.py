"""Acceptance IDs across real CLI entry points; only a loopback Manager is used."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

import test_tomcat_deploy as fixture


READER = Path(__file__).resolve().parents[2] / "project-workflow/scripts/acceptance_records.py"
DEPLOY_CLI = """
import importlib.util, pathlib, sys
spec = importlib.util.spec_from_file_location('acceptance_deploy_cli', sys.argv.pop(1))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
state = pathlib.Path(sys.argv.pop(1))
module.state_dir = lambda: state
sys.exit(module.main(sys.argv[1:]))
"""


class AcceptanceIdsCLITests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.DeployTests("runTest")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = self.fixture.root
        self.task = self.root / "task"
        self.task.mkdir()
        self.spec = self.task / "spec.md"
        self.spec.write_text("# Spec\n## Rules\n- R1: Preserve single-node behavior.\n"
                             "- R2: Preserve cluster behavior.\n## Acceptance criteria\n"
                             "- A1 (R1): Single-node result can be read back.\n"
                             "- A2 (R2): Cluster result can be read back.\n", encoding="utf-8")
        self.results = self.task / "acceptance.md"
        self.evidence = {}
        self.tickets = {}
        (self.task / "issues").mkdir()
        for ident in ("A1", "A2"):
            self.evidence[ident] = self.task / (ident + ".log")
            self.evidence[ident].write_text(ident + " actual fixture business result\n", encoding="utf-8")
            ticket = self.task / "issues" / (ident + ".md")
            ticket.write_text("# Ticket\n**Spec:** ../spec.md\n## Acceptance criteria\n"
                              f"- [ ] {ident} (R{ident[1:]}): See Spec.\n", encoding="utf-8")
            self.tickets[ident] = ticket
        self.outcomes = {"A1": {"status": "passed", "evidence": "A1.log"},
                         "A2": {"status": "pending"}}
        self.save_results()
        self.handoff = self.task / "handoff.json"
        self.scope = self.task / "handoff.json.scope.json"
        self.mapping = {"cluster": ["A2"]}
        self.handoff_data = {
            "schemaVersion": 2, "sourceRevision": "fixture-build",
            "checks": [{"name": name, "status": "passed", "evidence": "task/A1.log"}
                       for name in ("module-tests", "independent-review")],
            "artifacts": [{"application": "app", "path": "new.war",
                           "sha256": self.digest(self.fixture.war)}]}
        self.save_scope()

    @staticmethod
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def save_results(self):
        self.results.write_text("# Actual acceptance\n```acceptance-results\n" +
                                json.dumps({"spec": "spec.md", "results": self.outcomes}) +
                                "\n```\n", encoding="utf-8")

    def save_scope(self):
        self.scope.write_text(json.dumps({"schemaVersion": 2, "applications": {"app": {
            "spec": "spec.md", "results": "acceptance.md", "checks": self.mapping}}}), encoding="utf-8")
        self.handoff_data["scopeSha256"] = self.digest(self.scope)
        self.handoff.write_text(json.dumps(self.handoff_data), encoding="utf-8")

    def pass_a2(self):
        self.outcomes["A2"] = {"status": "passed", "evidence": "A2.log"}
        self.save_results()

    def acceptance_cli(self, ticket=None):
        args = [sys.executable, "-B", "-X", "utf8", str(READER), "--spec", str(self.spec), "--results", str(self.results)]
        if ticket:
            args.extend(("--ticket", str(self.tickets[ticket])))
        return subprocess.run(args, cwd=self.root, capture_output=True, encoding="utf-8", timeout=10)

    def deploy_cli(self, command, plan=None):
        args = [sys.executable, "-B", "-X", "utf8", "-c", DEPLOY_CLI, str(fixture.SCRIPT), str(self.fixture.state), command]
        if command == "deploy":
            args.extend(("--plan", str(plan or self.fixture.plan_path)))
        else:
            args.extend(("--config", str(self.fixture.cfg), "--environment", "test",
                         "--application", "app", "--handoff", str(self.handoff)))
            if command == "plan":
                args.extend(("--output", str(plan or self.fixture.plan_path)))
        return subprocess.run(args, cwd=self.root, capture_output=True, encoding="utf-8", timeout=10)

    def assert_passed(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def assert_failed(self, result, *details):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        for detail in details:
            self.assertIn(detail, result.stderr)

    def test_one_result_update_unblocks_ticket_final_and_handoff_without_copying_it(self):
        before = self.handoff.read_bytes(), self.scope.read_bytes()
        self.assert_passed(self.acceptance_cli("A1"))
        self.assert_failed(self.acceptance_cli("A2"), "A2")
        self.assert_failed(self.acceptance_cli(), "A2")
        for command in ("check-handoff", "plan"):
            self.assert_failed(self.deploy_cli(command), "A2", "cluster")
        self.assertEqual(self.fixture.server.events, [])
        self.pass_a2()
        for ticket in ("A1", "A2", None):
            self.assert_passed(self.acceptance_cli(ticket))
        self.assert_passed(self.deploy_cli("check-handoff"))
        self.assert_passed(self.deploy_cli("plan"))
        self.assertEqual((self.handoff.read_bytes(), self.scope.read_bytes()), before)
        plan = json.loads(self.fixture.plan_path.read_text())
        mapped = [item for item in plan["handoffEvidence"] if item["name"] == "cluster"]
        self.assertEqual(len(mapped), 1)
        self.assertEqual(mapped[0]["id"], "A2")
        self.assertEqual(mapped[0]["sha256"], self.digest(self.evidence["A2"]))
        self.assertEqual(Path(mapped[0]["path"]), self.evidence["A2"])
        self.assertEqual(self.fixture.puts(), [])

    def test_final_cannot_omit_a_spec_id_even_when_the_ticket_is_complete(self):
        del self.outcomes["A2"]
        self.save_results()
        self.assert_passed(self.acceptance_cli("A1"))
        self.assert_failed(self.acceptance_cli(), "A2")
        self.assert_failed(self.deploy_cli("check-handoff"), "A2", "cluster")

    def test_application_uses_distributed_records_and_includes_unmapped_spec_ids(self):
        self.pass_a2()
        owners = []
        for ident, ticket in self.tickets.items():
            result = {"status": "pending"} if ident == "A1" else {"status": "passed", "evidence": "../A2.log"}
            with ticket.open("a", encoding="utf-8") as output:
                output.write("\n## Evidence\n```acceptance-results\n" +
                             json.dumps({"spec": "../spec.md", "results": {ident: result}}) + "\n```\n")
            owners.append(ticket.relative_to(self.task).as_posix())
        scope = json.loads(self.scope.read_text())
        scope["applications"]["app"]["results"] = owners
        self.scope.write_text(json.dumps(scope))
        self.handoff_data["scopeSha256"] = self.digest(self.scope)
        self.handoff.write_text(json.dumps(self.handoff_data))
        self.assert_failed(self.deploy_cli("check-handoff"), "A1")
        self.assert_failed(self.deploy_cli("plan"), "A1")
        self.assertEqual(self.fixture.server.events, [])
        path = self.tickets["A1"]
        path.write_text(path.read_text().replace('"status": "pending"', '"status": "passed", "evidence": "../A1.log"'))
        self.assert_passed(self.deploy_cli("plan"))
        provenance = json.loads(self.fixture.plan_path.read_text())["handoffAcceptance"]
        self.assertEqual({Path(rec["path"]): rec["sha256"] for rec in provenance["records"]},
                         {p: self.digest(p) for p in self.tickets.values()})
        self.assertEqual({item["id"] for item in provenance["evidence"]}, {"A1", "A2"})

    def test_unknown_mapping_id_is_rejected_by_real_handoff_cli(self):
        self.pass_a2()
        self.mapping["cluster"] = ["A99"]
        self.save_scope()
        for command in ("check-handoff", "plan"):
            self.assert_failed(self.deploy_cli(command), "A99", "cluster")
        self.assertEqual(self.fixture.server.events, [])

    def test_one_gate_can_reuse_multiple_original_evidence_files(self):
        self.pass_a2()
        self.mapping["cluster"] = ["A1", "A2"]
        self.save_scope()
        self.assert_passed(self.deploy_cli("plan"))
        plan = json.loads(self.fixture.plan_path.read_text())
        mapped = [item for item in plan["handoffEvidence"] if item["name"] == "cluster"]
        self.assertEqual({item["id"]: item["sha256"] for item in mapped},
                         {ident: self.digest(path) for ident, path in self.evidence.items()})

    def test_manual_gate_cannot_override_or_duplicate_a_mapped_result(self):
        self.handoff_data["checks"].append({"name": "cluster", "status": "passed", "evidence": "task/A1.log"})
        self.save_scope()
        self.assert_failed(self.deploy_cli("check-handoff"), "A2")
        self.pass_a2()
        self.assert_failed(self.deploy_cli("check-handoff"), "Duplicate", "cluster")
        self.assert_failed(self.deploy_cli("plan"), "Duplicate", "cluster")
        self.assertEqual(self.fixture.server.events, [])

    def test_original_spec_results_and_evidence_drift_block_deploy_before_put(self):
        self.pass_a2()
        for name, path in (("spec", self.spec), ("results", self.results), ("evidence", self.evidence["A2"])):
            with self.subTest(changed=name):
                plan = self.root / "plans" / (name + ".json")
                self.assert_passed(self.deploy_cli("plan", plan))
                original = path.read_bytes()
                try:
                    path.write_bytes(original + b"\nChanged after planning.\n")
                    self.assert_failed(self.deploy_cli("deploy", plan))
                    self.assertEqual(self.fixture.puts(), [])
                finally:
                    path.write_bytes(original)

    def test_invalid_evidence_cannot_pass_any_consumer(self):
        self.pass_a2()
        empty = self.task / "empty.log"
        empty.write_text(" \n", encoding="utf-8")
        for evidence in ("empty.log", "missing.log", "issues", "https://example.invalid/evidence"):
            with self.subTest(evidence=evidence):
                self.outcomes["A2"]["evidence"] = evidence
                self.save_results()
                self.assert_failed(self.acceptance_cli("A2"), "A2")
                self.assert_failed(self.acceptance_cli(), "A2")
                self.assert_failed(self.deploy_cli("check-handoff"), "A2")
        self.assertEqual(self.fixture.server.events, [])


if __name__ == "__main__":
    unittest.main()
