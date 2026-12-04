"""Loopback-only behavioral checks; never contact a real Tomcat or application."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

SCRIPT = Path(__file__).with_name("tomcat_deploy.py")
spec = importlib.util.spec_from_file_location("tomcat_deploy", SCRIPT)
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, code, body="", location=None):
        self.send_response(code)
        if location:
            self.send_header("Location", location)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body.encode())

    def do_GET(self):
        s = self.server
        s.events.append(("GET", self.path, self.headers.get("Authorization")))
        if self.path == "/manager/text/list":
            if s.list_redirect:
                return self.respond(302, location=s.list_redirect)
            if s.list_fail:
                return self.respond(200, "FAIL - secret server payload")
            rows = "" if s.baseline is None else "/app:%s:0:%s\n" % (s.baseline["state"], s.baseline["docBase"])
            return self.respond(200, "OK - Listed applications\n" + rows + s.extra_rows)
        if s.check_redirect:
            return self.respond(302, location=s.check_redirect)
        if self.path == "/ready":
            s.ready_calls += 1
            return self.respond(503 if s.ready_calls <= s.delay_ready else 200, "READY")
        if s.version_unavailable:
            self.connection.shutdown(socket.SHUT_RDWR)
            self.connection.close()
            return
        if s.version_sequence:
            status, body = s.version_sequence[0]
            if len(s.version_sequence) > 1:
                s.version_sequence.pop(0)
            return self.respond(status, body)
        return self.respond(s.version_status, s.version)

    def do_PUT(self):
        s = self.server
        s.events.append(("PUT", self.path, self.headers.get("Authorization")))
        s.payloads.append(self.rfile.read(int(self.headers["Content-Length"])))
        if s.unknown_put:
            self.connection.shutdown(socket.SHUT_RDWR)
            self.connection.close()
            return
        if s.put_redirect:
            return self.respond(307, location=s.put_redirect)
        if s.put_fail:
            return self.respond(200, "FAIL - secret server payload")
        s.baseline = {"state": s.after_put_state, "docBase": "app"}
        if s.after_put_version is not None:
            s.version = s.after_put_version
            s.version_status = 200
            s.version_unavailable = False
        self.respond(200, "OK - Deployed application\n")


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "user-state"
        self.addCleanup(patch.stopall)
        patch.object(d, "state_dir", return_value=self.state).start()
        patch.dict(os.environ, {"TEST_MANAGER_USER": "fixture-user", "TEST_MANAGER_PASS": "fixture-password"}).start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        for key, value in {"events": [], "payloads": [], "baseline": None, "extra_rows": "", "version": "build-new",
                           "list_redirect": None, "check_redirect": None, "put_redirect": None,
                           "list_fail": False, "put_fail": False, "unknown_put": False,
                           "delay_ready": 0, "ready_calls": 0, "after_put_state": "running",
                           "version_status": 200, "version_unavailable": False,
                           "after_put_version": None, "version_sequence": []}.items():
            setattr(self.server, key, value)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.base = "http://127.0.0.1:%d" % self.server.server_port
        self.war = self.root / "new.war"
        self.war.write_bytes(b"fixture new WAR")
        self.old = self.root / "old.war"
        self.old.write_bytes(b"fixture previous WAR")
        self.cfg = self.root / "docs" / "deployment.json"
        self.cfg.parent.mkdir()
        self.app = {"contextPath": "/app", "artifact": "new.war", "previousArtifact": "old.war",
                    "checks": self.make_checks("build-new"), "previousChecks": self.make_checks("build-old"),
                    "readinessTimeoutSeconds": 1}
        self.data = {"schemaVersion": 1, "projectRoot": "..", "environments": {"test": {
            "managerUrl": self.base + "/manager/text", "usernameEnv": "TEST_MANAGER_USER",
            "passwordEnv": "TEST_MANAGER_PASS", "timeoutSeconds": 1, "applications": {"app": self.app}}}}
        self.save_config()
        self.plan_path = self.root / "plans" / "deploy.json"

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def make_checks(self, version):
        return [{"kind": "readiness", "url": self.base + "/ready", "status": 200, "contains": "READY"},
                {"kind": "version", "url": self.base + "/version", "status": 200, "equals": version}]

    def save_config(self):
        self.cfg.write_text(json.dumps(self.data), encoding="utf-8")

    def plan(self, rollback=False, handoff=None):
        return d.plan(self.cfg, "test", "app", self.plan_path, rollback, handoff)

    def puts(self):
        return [x for x in self.server.events if x[0] == "PUT"]

    def journal(self):
        paths = list((self.state / "journals").glob("*.json"))
        self.assertEqual(len(paths), 1)
        return json.loads(paths[0].read_text())

    def test_new_deploy_snapshot_and_auth_isolation(self):
        plan = self.plan()
        self.war.write_bytes(b"later build must not deploy")
        self.assertEqual(d.execute(self.plan_path)["status"], "verified")
        self.assertEqual(self.server.payloads, [b"fixture new WAR"])
        self.assertEqual(self.puts()[0][1], "/manager/text/deploy?path=%2Fapp&update=true")
        self.assertEqual(self.journal()["status"], "verified")
        for method, path, auth in self.server.events:
            self.assertEqual(auth is not None, path.startswith("/manager/text/"))
        self.assertNotIn("fixture-password", json.dumps(plan) + json.dumps(self.journal()))

    def test_update_running_and_stopped(self):
        for state in ("running", "stopped"):
            with self.subTest(state=state):
                self.plan_path = self.root / state / "plan.json"
                self.server.baseline = {"state": state, "docBase": "app"}
                self.assertEqual(self.plan()["baseline"]["state"], state)
                d.execute(self.plan_path)
        self.assertEqual(len(self.puts()), 2)

    def test_manager_200_fail_is_failure_and_no_retry(self):
        self.plan()
        self.server.put_fail = True
        with self.assertRaisesRegex(d.DeployError, "did not report OK"):
            d.execute(self.plan_path)
        self.assertEqual(self.journal()["status"], "failed_or_uncertain")
        with self.assertRaises(d.DeployError):
            d.execute(self.plan_path)
        self.assertEqual(len(self.puts()), 1)

    def test_unknown_put_not_retried_and_plan_cannot_replay(self):
        self.plan()
        self.server.unknown_put = True
        with self.assertRaises(Exception):
            d.execute(self.plan_path)
        with self.assertRaises(d.DeployError):
            d.execute(self.plan_path)
        self.assertEqual(len(self.puts()), 1)
        self.assertEqual(self.journal()["status"], "failed_or_uncertain")

    def test_list_fail_blocks_plan(self):
        self.server.list_fail = True
        with self.assertRaises(d.DeployError):
            self.plan()
        self.assertFalse(self.plan_path.exists())

    def test_manager_and_check_redirects_never_followed(self):
        self.server.list_redirect = self.base + "/stolen"
        with self.assertRaises(d.DeployError):
            self.plan()
        self.assertFalse(any(x[1] == "/stolen" for x in self.server.events))
        self.server.list_redirect = None
        self.plan()
        self.server.check_redirect = self.base + "/stolen"
        with self.assertRaises(d.DeployError):
            d.execute(self.plan_path)
        self.assertFalse(any(x[1] == "/stolen" for x in self.server.events))
        self.assertEqual(len(self.puts()), 1)

    def test_put_redirect_never_followed(self):
        self.plan()
        self.server.put_redirect = self.base + "/stolen"
        with self.assertRaises(d.DeployError):
            d.execute(self.plan_path)
        self.assertFalse(any(x[1] == "/stolen" for x in self.server.events))

    def test_snapshot_checksum_drift_blocks_put(self):
        plan = self.plan()
        Path(plan["artifactSnapshot"]).write_bytes(b"tampered")
        with self.assertRaisesRegex(d.DeployError, "checksum"):
            d.execute(self.plan_path)
        self.assertEqual(self.puts(), [])

    def test_config_drift_blocks_put(self):
        self.plan()
        self.app["contextPath"] = "/other"
        self.save_config()
        with self.assertRaisesRegex(d.DeployError, "Configuration changed"):
            d.execute(self.plan_path)
        self.assertEqual(self.puts(), [])

    def test_plan_digest_drift_blocks_put(self):
        plan = self.plan()
        plan["contextPath"] = "/other"
        self.plan_path.write_text(json.dumps(plan))
        with self.assertRaisesRegex(d.DeployError, "Plan checksum"):
            d.execute(self.plan_path)
        self.assertEqual(self.puts(), [])

    def test_remote_baseline_drift_blocks_put(self):
        self.plan()
        self.server.baseline = {"state": "stopped", "docBase": "different"}
        with self.assertRaisesRegex(d.DeployError, "Remote target changed"):
            d.execute(self.plan_path)
        self.assertEqual(self.puts(), [])

    def test_same_manager_state_but_version_drift_blocks_put(self):
        self.server.baseline = {"state": "running", "docBase": "app"}
        self.plan()
        self.server.version = "externally-deployed-version"
        with self.assertRaisesRegex(d.DeployError, "Remote target changed"):
            d.execute(self.plan_path)
        self.assertEqual(self.puts(), [])

    def test_manager_stopped_after_ok_put_is_failure(self):
        self.plan()
        self.server.after_put_state = "stopped"
        with self.assertRaisesRegex(d.DeployError, "not running"):
            d.execute(self.plan_path)
        self.assertEqual(self.journal()["status"], "failed_or_uncertain")
        self.assertEqual(len(self.puts()), 1)

    def test_shared_lock_blocks_second_process(self):
        plan = self.plan()
        with d.locked(plan):
            code = ("import importlib.util, pathlib; s=importlib.util.spec_from_file_location('d', %r); "
                    "d=importlib.util.module_from_spec(s); s.loader.exec_module(d); "
                    "d.state_dir=lambda:pathlib.Path(%r); d.execute(%r)") % (str(SCRIPT), str(self.state), str(self.plan_path))
            result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Deployment lock exists", result.stderr)
        self.assertEqual(self.puts(), [])

    def test_stale_lock_not_silently_overridden(self):
        plan = self.plan()
        d.write_new(d.lock_path(plan), {"pid": -1})
        with self.assertRaisesRegex(d.DeployError, "lock exists"):
            d.execute(self.plan_path)
        self.assertTrue(d.lock_path(plan).exists())

    def test_delayed_readiness_eventually_passes(self):
        self.server.delay_ready = 1
        self.plan()
        d.execute(self.plan_path)
        self.assertGreaterEqual(self.server.ready_calls, 2)
        self.assertEqual(len(self.puts()), 1)

    def test_version_mismatch_fails_without_rollback(self):
        self.server.version = "build-unknown"
        self.plan()
        with self.assertRaisesRegex(d.DeployError, "verification timed out"):
            d.execute(self.plan_path)
        self.assertEqual(len(self.puts()), 1)
        self.assertEqual(self.journal()["status"], "failed_or_uncertain")

    def test_exact_versions_for_deploy_and_rollback_with_legacy_configs_and_plans(self):
        for rollback in (False, True):
            expected = "build-old" if rollback else "build-new"
            operation = "rollback" if rollback else "deploy"
            for legacy in (False, True):
                for body in (expected + "0", "prefix " + expected, expected + " suffix", " \n" + expected + "\t"):
                    with self.subTest(operation=operation, legacy=legacy, body=body):
                        self.plan_path = self.root / (operation + str(legacy) + str(len(self.server.payloads))) / "plan.json"
                        selected = self.app["previousChecks" if rollback else "checks"][1]
                        selected.pop("contains", None)
                        selected.pop("equals", None)
                        selected["contains" if legacy else "equals"] = expected
                        self.save_config()
                        self.server.baseline = {"state": "running", "docBase": "app"}
                        self.server.version = "build-before"
                        plan = self.plan(rollback)
                        if legacy:
                            del plan["baseline"]["versionKnown"]
                            del plan["planSha256"]
                            plan["planSha256"] = d.digest(d.canonical(plan))
                            self.plan_path.write_text(json.dumps(plan))
                        self.server.after_put_version = body
                        if body.strip() == expected:
                            self.assertEqual(d.execute(self.plan_path, operation)["status"], "verified")
                        else:
                            with self.assertRaisesRegex(d.DeployError, "verification timed out"):
                                d.execute(self.plan_path, operation)
                        self.assertEqual(self.server.payloads[-1], self.old.read_bytes() if rollback else self.war.read_bytes())
        self.assertEqual(len(self.puts()), 16)

    def test_json_version_field_is_an_exact_string_for_deploy_and_rollback(self):
        responses = ['{"build":"build-new0"}', '{"build":"build-new","other":"anything"}',
                     '{"build":" build-new "}', '{"other":"build-new"}', '{"build":42}',
                     '["build-new"]', 'invalid JSON']
        for rollback in (False, True):
            expected = "build-old" if rollback else "build-new"
            operation = "rollback" if rollback else "deploy"
            for index, template in enumerate(responses):
                with self.subTest(operation=operation, response=template):
                    self.plan_path = self.root / (operation + "json" + str(index)) / "plan.json"
                    selected = self.app["previousChecks" if rollback else "checks"][1]
                    selected.update({"equals": expected, "jsonField": "build"})
                    self.save_config()
                    self.server.baseline = None
                    self.server.after_put_version = template.replace("build-new", expected)
                    self.plan(rollback)
                    if index == 1:
                        self.assertEqual(d.execute(self.plan_path, operation)["status"], "verified")
                    else:
                        with self.assertRaisesRegex(d.DeployError, "verification timed out"):
                            d.execute(self.plan_path, operation)
        self.assertEqual(len(self.puts()), 14)

    def test_readiness_remains_a_substring_check(self):
        self.app["checks"][0]["contains"] = "EAD"
        self.save_config()
        self.plan()
        self.assertEqual(d.execute(self.plan_path)["status"], "verified")

    def test_invalid_version_contract_rejected_before_network(self):
        for fields in ({"equals": "build-new", "contains": "build"}, {"equals": " build-new "},
                       {"equals": 42}, {"equals": "build-new", "jsonField": ""},
                       {"equals": "build-new", "jsonField": []}):
            with self.subTest(fields=fields):
                self.app["checks"][1] = {"kind": "version", "url": self.base + "/version", "status": 200, **fields}
                self.save_config()
                with self.assertRaises(d.DeployError):
                    self.plan()
        self.assertEqual(self.server.events, [])

    def test_unknown_running_version_is_explicit_in_normal_plan_and_status(self):
        self.server.baseline = {"state": "running", "docBase": "app"}
        for index, (status, body, json_field) in enumerate(((503, "error", False), (204, "", False),
                (201, "build-old", False), (200, " \n", False), (200, "invalid JSON", True),
                (200, '{"build":42}', True), (200, '{"build":"build-old"}', True))):
            with self.subTest(status=status, body=body):
                self.plan_path = self.root / ("unknown" + str(index)) / "plan.json"
                check = self.app["checks"][1]
                check.pop("jsonField", None)
                if json_field:
                    check["jsonField"] = "build"
                self.save_config()
                self.server.version_status, self.server.version = status, body
                self.assertEqual(self.plan()["baseline"]["versionKnown"], index == 6)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(d.main(["status", "--config", str(self.cfg), "--environment", "test",
                                             "--application", "app"]), 0)
                self.assertEqual(json.loads(output.getvalue())["baseline"]["versionKnown"], index == 6)

    def test_final_version_failure_cannot_be_verified(self):
        self.plan()
        self.server.version_sequence = [(200, "build-new"), (503, "unavailable")]
        with self.assertRaisesRegex(d.DeployError, "verification timed out"):
            d.execute(self.plan_path)
        self.assertEqual(len(self.puts()), 1)
        self.assertEqual(self.journal()["status"], "failed_or_uncertain")

    def test_explicit_rollback_uses_previous_checksum_and_checks(self):
        self.server.version = "build-old"
        plan = self.plan(rollback=True)
        self.assertEqual(plan["artifactSha256"], d.digest(self.old.read_bytes()))
        with self.assertRaisesRegex(d.DeployError, "Wrong plan operation"):
            d.execute(self.plan_path)
        d.execute(self.plan_path, "rollback")
        self.assertEqual(self.server.payloads, [self.old.read_bytes()])

    def test_running_version_503_can_be_planned_and_rolled_back(self):
        self.server.baseline = {"state": "running", "docBase": "app"}
        self.server.version_status = 503
        plan = self.plan(rollback=True)
        self.assertEqual(plan["baseline"]["versionFingerprints"], [{"status": 503}])
        self.assertFalse(plan["baseline"]["versionKnown"])
        self.server.after_put_version = "build-old"
        d.execute(self.plan_path, "rollback")
        self.assertEqual(self.journal()["status"], "verified")
        self.assertEqual(len(self.puts()), 1)

    def test_running_version_connection_failure_can_be_rolled_back(self):
        self.server.baseline = {"state": "running", "docBase": "app"}
        self.server.version_unavailable = True
        plan = self.plan(rollback=True)
        self.assertEqual(plan["baseline"]["versionFingerprints"], [{"unavailable": "transport"}])
        self.assertFalse(plan["baseline"]["versionKnown"])
        self.server.after_put_version = "build-old"
        d.execute(self.plan_path, "rollback")
        self.assertEqual(self.journal()["status"], "verified")
        self.assertEqual(len(self.puts()), 1)

    def test_invalid_json_running_version_can_be_explicitly_rolled_back(self):
        self.app["previousChecks"][1]["jsonField"] = "build"
        self.save_config()
        self.server.baseline = {"state": "running", "docBase": "app"}
        self.server.version = "invalid JSON"
        self.assertFalse(self.plan(rollback=True)["baseline"]["versionKnown"])
        self.server.after_put_version = '{"build":"build-old"}'
        self.assertEqual(d.execute(self.plan_path, "rollback")["status"], "verified")
        self.assertEqual(self.server.payloads, [self.old.read_bytes()])

    def test_unavailable_version_observation_drift_blocks_rollback(self):
        self.server.baseline = {"state": "running", "docBase": "app"}
        self.server.version_status = 503
        self.plan(rollback=True)
        self.server.version_status = 404
        with self.assertRaisesRegex(d.DeployError, "Remote target changed"):
            d.execute(self.plan_path, "rollback")
        self.assertEqual(self.puts(), [])

    def test_full_cli_init_handoff_deploy_and_rollback(self):
        def run(*args):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(d.main(list(args)), 0)
            return json.loads(output.getvalue())

        project = self.root / "cli-project"
        initialized = run("init", "--project-root", str(project))
        cfg = Path(initialized["config"])
        data = json.loads(json.dumps(self.data))
        app = data["environments"]["test"]["applications"]["app"]
        app["artifact"] = "../new.war"
        app["previousArtifact"] = "../old.war"
        cfg.write_text(json.dumps(data))
        handoff_path = project / ".project-workflow" / "handoff.json"
        handoff_path.parent.mkdir()
        (handoff_path.parent / "tests.log").write_text("fixture tests passed")
        (handoff_path.parent / "review.md").write_text("fixture independent review passed")
        handoff_path.write_text(json.dumps({"schemaVersion": 1, "sourceRevision": "cli-fixture", "checks": [
            {"name": "module-tests", "status": "passed", "evidence": ".project-workflow/tests.log"},
            {"name": "independent-review", "status": "passed", "evidence": ".project-workflow/review.md"}], "artifacts": [
            {"application": "app", "path": "../new.war", "sha256": d.digest(self.war.read_bytes())}]}))
        common = ("--config", str(cfg), "--environment", "test", "--application", "app")
        deployment = project / "plans" / "deployment.json"
        rollback = project / "plans" / "rollback.json"
        run("plan", *common, "--output", str(deployment), "--handoff", str(handoff_path))
        self.assertEqual(run("status", *common)["baseline"], None)
        self.assertEqual(run("deploy", "--plan", str(deployment))["status"], "verified")
        run("plan", *common, "--rollback", "--output", str(rollback))
        self.server.after_put_version = "build-old"
        self.assertEqual(run("rollback", "--plan", str(rollback))["status"], "verified")
        self.assertEqual(self.server.payloads, [self.war.read_bytes(), self.old.read_bytes()])
        self.assertEqual(len(list((self.state / "journals").glob("*.json"))), 2)

    def test_reject_missing_checks_and_versioned_or_manager_target(self):
        cases = [{"checks": []}, {"checks": self.make_checks("")}, {"contextPath": "/app##42"},
                 {"contextPath": "/manager"}, {"contextPath": "/host-manager"}]
        for changes in cases:
            with self.subTest(changes=changes):
                original = dict(self.app)
                self.app.update(changes)
                self.save_config()
                with self.assertRaises(d.DeployError):
                    self.plan()
                self.app.clear()
                self.app.update(original)
        self.assertEqual(self.puts(), [])

    def test_parallel_remote_context_and_docbase_refused(self):
        self.server.extra_rows = "/app##42:running:0:app##42\n"
        with self.assertRaisesRegex(d.DeployError, "ambiguous"):
            self.plan()
        self.server.extra_rows = ""
        self.server.baseline = {"state": "running", "docBase": "app##42"}
        with self.assertRaisesRegex(d.DeployError, "ambiguous"):
            self.plan()

    def test_unsafe_urls_and_plaintext_credentials_refused(self):
        env = self.data["environments"]["test"]
        for unsafe in ("http://example.com/manager/text", "https://user:pass@example.com/manager/text",
                       "http://@127.0.0.1/manager/text",
                       self.base + "/manager/text?x=1", self.base + "/manager/text#x"):
            env["managerUrl"] = unsafe
            self.save_config()
            with self.assertRaises(d.DeployError):
                self.plan()
        env["managerUrl"] = self.base + "/manager/text"
        env["password"] = "plaintext"
        self.save_config()
        with self.assertRaises(d.DeployError):
            self.plan()

    def make_handoff(self):
        path = self.root / ".project-workflow" / "handoff.json"
        path.parent.mkdir(exist_ok=True)
        (path.parent / "tests.log").write_text("fixture tests passed")
        (path.parent / "review.md").write_text("fixture independent review passed")
        data = {"schemaVersion": 1, "sourceRevision": "fixture-revision", "checks": [
            {"name": "module-tests", "status": "passed", "evidence": ".project-workflow/tests.log"},
            {"name": "independent-review", "status": "passed", "evidence": ".project-workflow/review.md"}], "artifacts": [
                {"application": "app", "path": "new.war", "sha256": d.digest(self.war.read_bytes())}]}
        path.write_text(json.dumps(data))
        return path, data

    def test_handoff_success(self):
        path, data = self.make_handoff()
        plan = self.plan(handoff=path)
        self.assertEqual(plan["handoffSha256"], d.digest(path.read_bytes()))
        d.execute(self.plan_path)

    def scoped_handoff(self, applications):
        path, data = self.make_handoff()
        scope = path.with_name(path.name + ".scope.json")
        scope.write_text(json.dumps({"schemaVersion": 1, "applications": applications}), encoding="utf-8")
        data.update(schemaVersion=2, scopeSha256=d.digest(scope.read_bytes()))
        path.write_text(json.dumps(data), encoding="utf-8")
        return path, data, scope

    def test_development_and_plan_consume_the_same_selected_scope(self):
        self.app["requiredHandoffChecks"] = ["business-acceptance"]
        self.save_config()
        path, data, scope = self.scoped_handoff({"app": ["single-node", "cluster"], "other": ["unrelated"]})
        args = ["--config", str(self.cfg), "--environment", "test", "--application", "app", "--handoff", str(path)]
        # Preserve the independent scope decision while the producer fills in results.
        for name in ("business-acceptance", "single-node", "cluster"):
            with self.subTest(missing=name):
                errors = []
                for argv in (["check-handoff", *args], ["plan", *args, "--output", str(self.plan_path)]):
                    error = io.StringIO()
                    with contextlib.redirect_stderr(error):
                        self.assertEqual(d.main(argv), 1)
                    self.assertIn(name, error.getvalue())
                    errors.append(error.getvalue())
                self.assertEqual(errors[0], errors[1])
                self.assertEqual(self.server.events, [])
                self.assertFalse(self.plan_path.parent.exists())
                data["checks"].append({"name": name, "status": "passed", "evidence": ".project-workflow/tests.log"})
                path.write_text(json.dumps(data), encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(d.main(["check-handoff", *args]), 0)
        checked = json.loads(output.getvalue())
        self.assertEqual(checked["status"], "passed")
        self.assertEqual(self.server.events, [])
        plan = self.plan(handoff=path)
        for key in ("handoffEvidence", "handoffScopeSha256", "artifactSha256"):
            self.assertEqual(checked[key], plan[key])
        self.assertEqual(Path(plan["handoffScope"]), scope)
        self.assertEqual(d.execute(self.plan_path)["status"], "verified")

    def test_scoped_handoff_refuses_wrong_application_changed_or_missing_scope(self):
        path, data, scope = self.scoped_handoff({"other": ["cluster"]})
        with self.assertRaisesRegex(d.DeployError, "application missing"):
            self.plan(handoff=path)
        scope.write_text(json.dumps({"schemaVersion": 1, "applications": {"app": []}}))
        with self.assertRaisesRegex(d.DeployError, "scope checksum"):
            self.plan(handoff=path)
        scope.unlink()
        with self.assertRaisesRegex(d.DeployError, "Missing handoff scope"):
            self.plan(handoff=path)
        self.assertEqual(self.server.events, [])
        self.assertFalse(self.plan_path.parent.exists())

    def test_scoped_plan_rechecks_approved_bytes_before_manager_access(self):
        path, _, scope = self.scoped_handoff({"app": []})
        self.plan(handoff=path)
        self.server.events.clear()
        scope.write_bytes(scope.read_bytes() + b"\n")
        with self.assertRaisesRegex(d.DeployError, "scope checksum"):
            d.execute(self.plan_path)
        self.assertEqual(self.server.events, [])

    def test_legacy_handoff_with_scope_never_falls_back_to_fixed_checks(self):
        path, _ = self.make_handoff()
        scope = path.with_name(path.name + ".scope.json")
        self.plan(handoff=path)
        self.server.events.clear()
        scope.write_text("invalid JSON")
        with self.assertRaisesRegex(d.DeployError, "scope JSON"):
            d.execute(self.plan_path)
        scope.write_text(json.dumps({"schemaVersion": 1, "applications": {"app": ["cluster"]}}))
        with self.assertRaisesRegex(d.DeployError, "cluster"):
            d.execute(self.plan_path)
        scope.write_text(json.dumps({"schemaVersion": 1, "applications": {"app": []}}))
        with self.assertRaisesRegex(d.DeployError, "Handoff changed"):
            d.execute(self.plan_path)
        self.assertEqual(self.server.events, [])
        other_plan = self.root / "approved.json"
        d.plan(self.cfg, "test", "app", other_plan, handoff_path=path)
        self.server.events.clear()
        scope.unlink()
        with self.assertRaisesRegex(d.DeployError, "Handoff changed"):
            d.execute(other_plan)
        self.assertEqual(self.server.events, [])

    def test_handoff_requires_tests_and_independent_review(self):
        for missing in ("module-tests", "independent-review", "both"):
            with self.subTest(missing=missing):
                path, data = self.make_handoff()
                data["checks"] = [check for check in data["checks"] if check["name"] != missing]
                if missing == "both":
                    data["checks"] = [{"name": "arbitrary", "status": "passed",
                                       "evidence": ".project-workflow/tests.log"}]
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(d.DeployError, "required.*checks"):
                    self.plan(handoff=path)
        self.assertEqual(self.server.events, [])
        self.assertFalse(self.plan_path.exists())

    def test_handoff_evidence_must_be_nonempty_readable_local_file(self):
        for evidence in ("missing.log", ".project-workflow", "empty.log", "whitespace.log",
                         "https://example.invalid/evidence", "file:///evidence", "//server/share/evidence",
                         "\\\\server\\share\\evidence", "/\\server/share/evidence"):
            with self.subTest(evidence=evidence):
                path, data = self.make_handoff()
                (self.root / "empty.log").touch()
                (self.root / "whitespace.log").write_text(" \n\t")
                data["checks"][0]["evidence"] = evidence
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(d.DeployError, "evidence"):
                    self.plan(handoff=path)
        path, _ = self.make_handoff()
        original_read = Path.read_bytes
        def unreadable_evidence(candidate):
            if candidate.name == "tests.log":
                raise PermissionError
            return original_read(candidate)
        with patch.object(Path, "read_bytes", unreadable_evidence):
            with self.assertRaisesRegex(d.DeployError, "evidence"):
                d.handoff(path, d.config(self.cfg, "test", "app"), d.digest(self.war.read_bytes()))
        self.assertEqual(self.server.events, [])

    def test_handoff_duplicate_check_names_rejected(self):
        path, data = self.make_handoff()
        data["checks"].append(dict(data["checks"][0]))
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(d.DeployError, "Duplicate"):
            self.plan(handoff=path)

    def test_handoff_project_required_check_cannot_be_omitted_or_failed(self):
        self.app["requiredHandoffChecks"] = ["single-node", "cluster"]
        self.save_config()
        path, data = self.make_handoff()
        with self.assertRaisesRegex(d.DeployError, "required.*checks"):
            self.plan(handoff=path)
        data["checks"].extend({"name": name, "status": "passed", "evidence": ".project-workflow/tests.log"}
                              for name in ("single-node", "cluster"))
        data["checks"][-1]["status"] = "blocked"
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(d.DeployError, "must all pass"):
            self.plan(handoff=path)
        data["checks"][-1]["status"] = "passed"
        path.write_text(json.dumps(data))
        self.plan(handoff=path)
        d.execute(self.plan_path)

    def test_invalid_project_handoff_check_policy_rejected(self):
        for value in ("cluster", [""], [" cluster"], [None], ["cluster", "cluster"]):
            with self.subTest(value=value):
                self.app["requiredHandoffChecks"] = value
                self.save_config()
                with self.assertRaisesRegex(d.DeployError, "requiredHandoffChecks"):
                    self.plan()
        self.assertEqual(self.server.events, [])

    def test_external_release_does_not_require_development_handoff(self):
        self.app["requiredHandoffChecks"] = ["business-acceptance"]
        self.save_config()
        self.assertNotIn("handoff", self.plan())
        d.execute(self.plan_path)
        self.assertEqual(len(self.puts()), 1)

    def test_legacy_handoff_plan_requires_regeneration(self):
        path, _ = self.make_handoff()
        plan = self.plan(handoff=path)
        del plan["handoffEvidence"]
        del plan["planSha256"]
        plan["planSha256"] = d.digest(d.canonical(plan))
        self.plan_path.write_text(json.dumps(plan))
        with self.assertRaisesRegex(d.DeployError, "Handoff changed"):
            d.execute(self.plan_path)
        self.assertEqual(self.puts(), [])

    def test_handoff_evidence_drift_or_deletion_blocks_put(self):
        path, _ = self.make_handoff()
        self.plan(handoff=path)
        evidence = self.root / ".project-workflow" / "review.md"
        evidence.write_text("different review")
        with self.assertRaisesRegex(d.DeployError, "Handoff changed"):
            d.execute(self.plan_path)
        evidence.unlink()
        with self.assertRaisesRegex(d.DeployError, "evidence"):
            d.execute(self.plan_path)
        self.assertEqual(self.puts(), [])

    def test_handoff_absolute_local_evidence_supported(self):
        path, data = self.make_handoff()
        data["checks"][0]["evidence"] = str(self.root / ".project-workflow" / "tests.log")
        path.write_text(json.dumps(data))
        self.plan(handoff=path)
        d.execute(self.plan_path)

    def test_handoff_failed_check_or_artifact_mismatch(self):
        for change in ("failed", "blocked", "checksum", "path"):
            path, data = self.make_handoff()
            if change in ("failed", "blocked"):
                data["checks"][0]["status"] = change
            else:
                data["artifacts"][0]["sha256" if change == "checksum" else "path"] = "wrong"
            path.write_text(json.dumps(data))
            with self.assertRaises(d.DeployError):
                self.plan(handoff=path)
        self.assertEqual(self.puts(), [])

    def test_handoff_changed_after_plan_blocks_put(self):
        path, data = self.make_handoff()
        self.plan(handoff=path)
        data["sourceRevision"] = "different"
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(d.DeployError, "Handoff changed"):
            d.execute(self.plan_path)
        self.assertEqual(self.puts(), [])

    def test_init_draft_never_overwrites_and_cli_redacts_server_payload(self):
        root = self.root / "new-project"
        d.init(root)
        with self.assertRaises(FileExistsError):
            d.init(root)
        with self.assertRaises(d.DeployError):
            d.plan(root / "docs" / "deployment.json", "local", "application", self.plan_path)
        self.server.list_fail = True
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "plan", "--config", str(self.cfg),
                                 "--environment", "test", "--application", "app", "--output", str(self.plan_path)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("secret server payload", result.stderr + result.stdout)
        self.assertNotIn("fixture-password", result.stderr + result.stdout)


if __name__ == "__main__":
    unittest.main()
