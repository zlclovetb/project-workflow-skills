#!/usr/bin/env python3
"""Explicit, single-application Tomcat Manager deployment. Python stdlib only."""
import argparse
import base64
import contextlib
import hashlib
from http.client import HTTPException
import ipaddress
import json
import os
from pathlib import Path
import re
import runpy
import stat
import sys
import time
from urllib import error, parse, request
import uuid


class DeployError(Exception):
    pass


class HTTPStatusError(DeployError):
    def __init__(self, status):
        self.status = status
        super().__init__("HTTP request rejected (status %d; redirects disabled)" % status)


class TransportError(DeployError):
    pass


def require(ok, message):
    if not ok:
        raise DeployError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise DeployError("Cannot read valid JSON file") from None


def write_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")


def keys(value, allowed, required):
    require(isinstance(value, dict), "Expected JSON object")
    require(not (set(value) - set(allowed)), "Unknown configuration fields")
    require(set(required) <= set(value), "Missing configuration fields")


def url(value, manager=False):
    require(isinstance(value, str) and value and not re.search(r"[\s\\]", value), "Invalid URL")
    try:
        parsed = parse.urlsplit(value)
        port = parsed.port
    except ValueError:
        raise DeployError("Invalid URL") from None
    require(parsed.scheme in ("http", "https") and parsed.hostname and "@" not in parsed.netloc and not parsed.username
            and not parsed.password and not parsed.query and not parsed.fragment, "Invalid URL")
    host = parsed.hostname.lower()
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    require(parsed.scheme == "https" or loopback, "HTTP permitted only on loopback")
    require(port is None or 0 < port < 65536, "Invalid URL port")
    require("%" not in parsed.path and ".." not in parsed.path.split("/"), "Ambiguous URL path")
    if manager:
        require(parsed.path.rstrip("/") == "/manager/text", "managerUrl must end in /manager/text")
    return value.rstrip("/") if manager else value


def number(value, lower, upper, label):
    require(type(value) is int and lower <= value <= upper, "Invalid " + label)
    return value


def checks(value):
    require(isinstance(value, list) and value, "Configure readiness and version checks")
    kinds = set()
    for check in value:
        keys(check, ("kind", "url", "status", "contains", "equals", "jsonField"), ("kind", "url", "status"))
        require(check["kind"] in ("readiness", "version"), "Invalid check kind")
        kinds.add(check["kind"])
        url(check["url"])
        number(check["status"], 200, 299, "check status")
        if check["kind"] == "readiness":
            require("contains" in check and "equals" not in check and "jsonField" not in check,
                    "Readiness requires contains only")
        else:
            require(("equals" in check) != ("contains" in check), "Version requires exactly one of equals or legacy contains")
            if "jsonField" in check:
                require(isinstance(check["jsonField"], str) and bool(check["jsonField"].strip()),
                        "jsonField must name a top-level JSON field")
        expected = check.get("equals", check.get("contains"))
        require(isinstance(expected, str) and bool(expected.strip()), "Check requires expected body marker")
        if check["kind"] == "version":
            require(expected == expected.strip(), "Version expectation must not have surrounding whitespace")
    require(kinds == {"readiness", "version"}, "Configure readiness and version checks")
    return value


def version_value(check, body):
    if "jsonField" in check:
        try:
            data = json.loads(body)
        except ValueError:
            return None
        value = data.get(check["jsonField"]) if isinstance(data, dict) else None
        return value if isinstance(value, str) and value.strip() else None
    return body.strip() or None


def check_names(value):
    require(isinstance(value, list)
            and all(isinstance(name, str) and name and name == name.strip() for name in value),
            "requiredHandoffChecks must be an array of nonempty check names")
    require(len(set(value)) == len(value), "Duplicate requiredHandoffChecks")
    return value


def config(path, environment, application, rollback=False):
    path = Path(path).resolve()
    raw = path.read_bytes()
    data = json.loads(raw)
    keys(data, ("schemaVersion", "projectRoot", "environments"), ("schemaVersion", "projectRoot", "environments"))
    require(data["schemaVersion"] == 1, "Unsupported schemaVersion")
    require(isinstance(data["projectRoot"], str) and data["projectRoot"]
            and not Path(data["projectRoot"]).is_absolute(), "projectRoot must be relative to config directory")
    root = (path.parent / data["projectRoot"]).resolve()
    require(root.is_dir(), "projectRoot is not a directory")
    require(isinstance(data["environments"], dict) and environment in data["environments"], "Unknown environment")
    env = data["environments"][environment]
    keys(env, ("managerUrl", "usernameEnv", "passwordEnv", "applications", "timeoutSeconds"),
         ("managerUrl", "usernameEnv", "passwordEnv", "applications"))
    manager = url(env["managerUrl"], True)
    for key in ("usernameEnv", "passwordEnv"):
        require(isinstance(env[key], str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env[key]), "Invalid credential environment reference")
    require(env["usernameEnv"] != env["passwordEnv"], "Credential references must differ")
    timeout = number(env.get("timeoutSeconds", 10), 1, 60, "timeoutSeconds")
    require(isinstance(env["applications"], dict) and application in env["applications"], "Unknown application")
    app = env["applications"][application]
    keys(app, ("contextPath", "artifact", "checks", "previousArtifact", "previousChecks", "readinessTimeoutSeconds", "buildCommand", "requiredHandoffChecks"),
         ("contextPath", "artifact", "checks"))
    required_handoff = check_names(app.get("requiredHandoffChecks", []))
    context = app["contextPath"]
    require(isinstance(context, str) and (context == "/" or re.fullmatch(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", context)), "Invalid or versioned contextPath")
    require(context.lower() not in ("/manager", "/host-manager"), "Cannot deploy Manager itself")
    if "buildCommand" in app:
        require(isinstance(app["buildCommand"], list) and app["buildCommand"]
                and all(isinstance(x, str) and x for x in app["buildCommand"]), "buildCommand must be an argument array")
    artifact_key, checks_key = ("previousArtifact", "previousChecks") if rollback else ("artifact", "checks")
    require(isinstance(app.get(artifact_key), str) and app[artifact_key], "Configure explicit WAR artifact")
    artifact = (root / app[artifact_key]).resolve()
    require(artifact.suffix.lower() == ".war", "Artifact must be a WAR file")
    verify = checks(app.get(checks_key))
    readiness_timeout = number(app.get("readinessTimeoutSeconds", 60), 1, 300, "readinessTimeoutSeconds")
    target = {"config": str(path), "configSha256": digest(raw), "projectRoot": str(root), "environment": environment,
            "application": application, "managerUrl": manager, "usernameEnv": env["usernameEnv"],
            "passwordEnv": env["passwordEnv"], "contextPath": context, "artifactSource": str(artifact),
            "checks": verify, "timeoutSeconds": timeout, "readinessTimeoutSeconds": readiness_timeout}
    if "requiredHandoffChecks" in app:
        target["requiredHandoffChecks"] = required_handoff
    return target


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(address, timeout, auth=None, data=None):
    headers = {}
    if auth:
        headers["Authorization"] = "Basic " + base64.b64encode(auth.encode()).decode("ascii")
    if data is not None:
        headers["Content-Type"] = "application/octet-stream"
    req = request.Request(address, data=data, headers=headers, method="PUT" if data is not None else "GET")
    try:
        with request.build_opener(request.ProxyHandler({}), NoRedirect()).open(req, timeout=timeout) as response:
            require(200 <= response.status < 300, "Unexpected HTTP status")
            body = response.read(2 * 1024 * 1024 + 1)
            require(len(body) <= 2 * 1024 * 1024, "Response body exceeds limit")
            return response.status, body.decode("utf-8", errors="replace")
    except error.HTTPError as exc:
        raise HTTPStatusError(exc.code) from None
    except (error.URLError, TimeoutError, OSError, HTTPException):
        raise TransportError("HTTP request failed or timed out; outcome may be uncertain") from None


def credentials(target):
    username, password = (os.environ.get(target[key], "") for key in ("usernameEnv", "passwordEnv"))
    require(username and password and ":" not in username and not re.search(r"[\r\n]", username + password), "Credential environment variables missing or invalid")
    return username + ":" + password


def manager(target, action, auth, data=None):
    status, body = fetch(target["managerUrl"] + "/" + action, target["timeoutSeconds"], auth, data)
    require(status == 200, "Unexpected Manager HTTP status")
    lines = body.splitlines()
    require(lines and lines[0].startswith("OK -"), "Manager did not report OK")
    return lines[1:]


def baseline(target, auth):
    found = None
    for line in manager(target, "list", auth):
        parts = line.split(":", 3)
        require(len(parts) == 4, "Malformed Manager list")
        context, state, sessions, docbase = parts
        require(not (context.startswith(target["contextPath"] + "##") or
                     (context == target["contextPath"] and "##" in docbase)), "Parallel deployment target is ambiguous")
        if context == target["contextPath"]:
            require(found is None and state in ("running", "stopped"), "Ambiguous Manager target state")
            found = {"state": state, "docBase": docbase}
    if found and found["state"] == "running":
        found["versionFingerprints"] = []
        found["versionKnown"] = True
        for check in target["checks"]:
            if check["kind"] == "version":
                try:
                    status, body = fetch(check["url"], target["timeoutSeconds"])
                    observation = {"status": status, "bodySha256": digest(body.encode())}
                    found["versionKnown"] = (found["versionKnown"] and status == check["status"]
                                             and version_value(check, body) is not None)
                except HTTPStatusError as exc:
                    observation = {"status": exc.status}
                    found["versionKnown"] = False
                except TransportError:
                    observation = {"unavailable": "transport"}
                    found["versionKnown"] = False
                found["versionFingerprints"].append(observation)
    return found


def state_dir():
    return Path.home() / ".project-deploy-next"


def lock_path(target):
    parsed = parse.urlsplit(target["managerUrl"])
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    key = "%s://%s:%s%s" % (parsed.scheme, parsed.hostname.lower(), port, target["contextPath"])
    return state_dir() / "locks" / (digest(key.encode()) + ".lock")


@contextlib.contextmanager
def locked(target):
    path = lock_path(target)
    try:
        write_new(path, {"pid": os.getpid(), "createdAt": time.time()})
    except FileExistsError:
        raise DeployError("Deployment lock exists; inspect owner and journal before manual removal") from None
    try:
        yield
    finally:
        path.unlink()


def init(project_root):
    root = Path(project_root).resolve()
    path = root / "docs" / "deployment.json"
    write_new(path, {"schemaVersion": 1, "projectRoot": "..", "environments": {"local": {
        "managerUrl": "", "usernameEnv": "TOMCAT_MANAGER_USERNAME", "passwordEnv": "TOMCAT_MANAGER_PASSWORD",
        "applications": {"application": {"contextPath": "/application", "artifact": "target/application.war", "checks": []}}}}})
    return {"config": str(path), "draft": True}


def mapped_acceptance(entry, directory):
    keys(entry, ("spec", "results", "checks"), ("spec", "results", "checks"))
    mapping = entry["checks"]
    require(isinstance(mapping, dict), "Acceptance scope checks must map check names to acceptance IDs")
    check_names(list(mapping))
    for name, ids in mapping.items():
        require(isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids)
                and len(set(ids)) == len(ids), "Specify distinct acceptance IDs for " + json.dumps(name))
    helper = Path(__file__).resolve().parents[2] / "project-workflow/scripts/acceptance_records.py"
    require(helper.is_file(), "Acceptance ID mapping requires the project-workflow acceptance reader")
    reader = runpy.run_path(str(helper))
    try:
        spec = reader["local_path"](directory, entry["spec"])
        records = entry["results"] if isinstance(entry["results"], list) else [entry["results"]]
        require(records, "Acceptance scope requires a results record")
        state = reader["load_results"]([reader["local_path"](directory, path) for path in records], spec)
        for name, ids in mapping.items():
            unknown = sorted(set(ids) - state["definitions"].keys())
            require(not unknown, f"Unknown acceptance IDs for {name}: {json.dumps(unknown)}")
        # A release needs the final task result, including criteria without deployment check names.
        selected = reader["select_results"](state, list(state["definitions"]))
    except (ValueError, OSError) as exc:
        affected = set(getattr(exc, "ids", ()))
        checks = [name for name, ids in mapping.items() if affected.intersection(ids)]
        detail = "; handoff checks: " + ", ".join(checks) if checks else ""
        raise DeployError(str(exc) + detail) from None
    by_id = {item["id"]: item for item in selected}
    evidence = [{"name": name, **by_id[identifier]} for name, ids in mapping.items() for identifier in ids]
    provenance = {"spec": str(spec), "specSha256": state["spec_sha256"],
                  "records": state["source_records"], "evidence": selected}
    return evidence, provenance


def handoff_scope(path, data, application):
    scope_path = path.with_name(path.name + ".scope.json")
    require(not str(scope_path.resolve()).replace("\\", "/").startswith("//"), "Handoff scope must be a local file")
    try:
        mode = scope_path.stat().st_mode
    except FileNotFoundError:
        require(data["schemaVersion"] == 1 and not scope_path.is_symlink(),
                "Missing handoff scope; restore the approved scope file")
        return set(), [], {}
    except OSError:
        raise DeployError("Cannot read handoff scope file") from None
    require(stat.S_ISREG(mode), "Handoff scope must be a regular file")
    try:
        raw = scope_path.read_bytes()
    except OSError:
        raise DeployError("Cannot read handoff scope file") from None
    sha = digest(raw)
    if data["schemaVersion"] == 2:
        require(data["scopeSha256"] == sha, "Handoff scope checksum mismatch; verify the approved scope")
    def distinct_fields(pairs):
        fields = dict(pairs)
        require(len(fields) == len(pairs), "Duplicate field in handoff scope")
        return fields
    try:
        scope = json.loads(raw, object_pairs_hook=distinct_fields)
    except ValueError:
        raise DeployError("Invalid handoff scope JSON") from None
    keys(scope, ("schemaVersion", "applications"), ("schemaVersion", "applications"))
    require(type(scope["schemaVersion"]) is int and scope["schemaVersion"] in (1, 2), "Unsupported handoff scope version")
    applications = scope["applications"]
    require(isinstance(applications, dict) and application in applications, "Selected application missing from handoff scope")
    linkage = {"handoffScope": str(scope_path), "handoffScopeSha256": sha}
    entry = applications[application]
    if scope["schemaVersion"] == 1:
        return set(check_names(entry)), [], linkage
    require(data["schemaVersion"] == 2, "Acceptance ID mapping requires a v2 handoff with the approved scope checksum")
    evidence, linkage["handoffAcceptance"] = mapped_acceptance(entry, scope_path.parent)
    return set(entry["checks"]), evidence, linkage


def handoff(path, target, artifact_sha):
    path = Path(path).resolve()
    raw = path.read_bytes()
    data = json.loads(raw)
    require(isinstance(data, dict) and type(data.get("schemaVersion")) is int
            and data["schemaVersion"] in (1, 2), "Unsupported handoff schemaVersion")
    fields = ("schemaVersion", "sourceRevision", "checks", "artifacts")
    if data["schemaVersion"] == 2:
        fields += ("scopeSha256",)
    keys(data, fields, fields)
    require(isinstance(data["sourceRevision"], str) and data["sourceRevision"].strip(), "Invalid handoff revision")
    scoped, evidence, scope_linkage = handoff_scope(path, data, target["application"])
    required = {"module-tests", "independent-review"} | set(target.get("requiredHandoffChecks", [])) | scoped
    require(isinstance(data["checks"], list), "Handoff requires a checks array")
    names = {item["name"] for item in evidence}
    for check in data["checks"]:
        keys(check, ("name", "status", "evidence"), ("name", "status", "evidence"))
        require(isinstance(check["name"], str) and check["name"].strip(), "Invalid handoff check name")
        display_name = json.dumps(check["name"], ensure_ascii=False)
        require(check["status"] == "passed", "Handoff checks must all pass; unfinished check: " + display_name)
        require(isinstance(check["evidence"], str) and check["evidence"].strip(), "Missing evidence for check " + display_name)
        require(check["name"] == check["name"].strip() and check["name"] not in names,
                "Duplicate or padded handoff check name: " + display_name)
        names.add(check["name"])
        location = check["evidence"]
        require(not re.match(r"^[A-Za-z][A-Za-z0-9+.-]+:", location)
                and not location.replace("\\", "/").startswith("//"), "Handoff evidence must be a local file for " + display_name)
        try:
            evidence_path = (Path(target["projectRoot"]) / location).resolve()
            require(not str(evidence_path).replace("\\", "/").startswith("//") and evidence_path.is_file(),
                    "Handoff evidence must be a local file for " + display_name)
            content = evidence_path.read_bytes()
        except (OSError, ValueError):
            raise DeployError("Cannot read handoff evidence file for " + display_name) from None
        require(content.strip(), "Handoff evidence file must not be empty for " + display_name)
        evidence.append({"name": check["name"], "path": str(evidence_path), "sha256": digest(content)})
    missing = sorted(required - names)
    require(not missing, "Handoff missing required development checks: " + json.dumps(missing, ensure_ascii=False))
    require(isinstance(data["artifacts"], list), "Invalid handoff artifacts")
    selected = []
    for item in data["artifacts"]:
        keys(item, ("application", "path", "sha256"), ("application", "path", "sha256"))
        if item["application"] == target["application"]:
            selected.append(item)
    require(len(selected) == 1, "Handoff must identify one application artifact")
    item = selected[0]
    require(isinstance(item["path"], str) and (Path(target["projectRoot"]) / item["path"]).resolve()
            == Path(target["artifactSource"]), "Handoff artifact path mismatch")
    require(item["sha256"] == artifact_sha, "Handoff artifact checksum mismatch")
    return {"handoff": str(path), "handoffSha256": digest(raw), "handoffEvidence": evidence, **scope_linkage}


def plan(config_path, environment, application, output, rollback=False, handoff_path=None):
    target = config(config_path, environment, application, rollback)
    output = Path(output).resolve()
    require(not output.exists(), "Plan already exists")
    artifact = Path(target["artifactSource"]).read_bytes()
    sha = digest(artifact)
    linkage = handoff(handoff_path, target, sha) if handoff_path else {}
    snapshot = output.parent / "artifacts" / (sha + ".war")
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    try:
        with snapshot.open("xb") as stream:
            stream.write(artifact)
    except FileExistsError:
        require(digest(snapshot.read_bytes()) == sha, "Snapshot checksum mismatch")
    auth = credentials(target)
    target.update({"schemaVersion": 1, "id": uuid.uuid4().hex, "operation": "rollback" if rollback else "deploy",
                   "baseline": baseline(target, auth), "artifactSnapshot": str(snapshot), "artifactSha256": sha})
    target.update(linkage)
    target["planSha256"] = digest(canonical(target))
    write_new(output, target)
    return target


def load_plan(path, operation):
    plan_data = read_json(path)
    require(isinstance(plan_data, dict), "Invalid plan")
    recorded = plan_data.pop("planSha256", None)
    require(recorded == digest(canonical(plan_data)), "Plan checksum mismatch")
    require(plan_data.get("schemaVersion") == 1 and plan_data.get("operation") == operation, "Wrong plan operation")
    require(isinstance(plan_data.get("id"), str) and re.fullmatch(r"[a-f0-9]{32}", plan_data["id"]), "Invalid plan id")
    current = config(plan_data["config"], plan_data["environment"], plan_data["application"], operation == "rollback")
    require(all(plan_data.get(k) == v for k, v in current.items()), "Configuration changed; create a new plan")
    expected = Path(path).resolve().parent / "artifacts" / (plan_data["artifactSha256"] + ".war")
    require(Path(plan_data["artifactSnapshot"]).resolve() == expected.resolve(), "Snapshot destination changed")
    artifact = expected.read_bytes()
    require(digest(artifact) == plan_data["artifactSha256"], "Snapshot checksum mismatch")
    if "handoff" in plan_data:
        linkage_fields = ("handoff", "handoffSha256", "handoffEvidence", "handoffScope", "handoffScopeSha256", "handoffAcceptance")
        require(handoff(plan_data["handoff"], current, plan_data["artifactSha256"])
                == {k: plan_data[k] for k in linkage_fields if k in plan_data},
                "Handoff changed; create a new plan")
    plan_data["planSha256"] = recorded
    return plan_data, artifact


def health(target):
    deadline = time.monotonic() + target["readinessTimeoutSeconds"]
    while True:
        passed = True
        for check in target["checks"]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DeployError("Readiness/version verification timed out")
            try:
                status, body = fetch(check["url"], min(target["timeoutSeconds"], remaining))
                matches = (check["contains"] in body if check["kind"] == "readiness"
                           else version_value(check, body) == check.get("equals", check.get("contains")))
                passed = passed and status == check["status"] and matches
            except DeployError:
                passed = False
        if passed:
            return
        remaining = deadline - time.monotonic()
        require(remaining > 0, "Readiness/version verification timed out")
        time.sleep(min(0.5, remaining))


def execute(path, operation="deploy"):
    target, artifact = load_plan(path, operation)
    auth = credentials(target)
    with locked(target):
        current_baseline = baseline(target, auth)
        if current_baseline and target["baseline"] and "versionKnown" not in target["baseline"]:
            # Older plans still bind the same HTTP/body fingerprints.
            current_baseline.pop("versionKnown", None)
        require(current_baseline == target["baseline"], "Remote target changed; create a new plan")
        journal_path = state_dir() / "journals" / (target["id"] + ".json")
        journal = {"planSha256": target["planSha256"], "operation": operation,
                   "artifactSha256": target["artifactSha256"], "contextPath": target["contextPath"],
                   "status": "put_pending", "startedAt": time.time()}
        try:
            write_new(journal_path, journal)
        except FileExistsError:
            raise DeployError("Plan already attempted; inspect journal and create a fresh reviewed plan") from None
        try:
            action = "deploy?" + parse.urlencode({"path": target["contextPath"], "update": "true"})
            manager(target, action, auth, artifact)
            final = baseline(target, auth)
            require(final is not None and final["state"] == "running", "Manager target is not running after deployment")
            health(target)
            journal["status"] = "verified"
        except Exception:
            journal["status"] = "failed_or_uncertain"
            raise
        finally:
            journal_path.write_text(json.dumps(journal, indent=2) + "\n", encoding="utf-8")
    return {"status": "verified", "journal": str(journal_path), "artifactSha256": target["artifactSha256"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init").add_argument("--project-root", required=True)
    for name in ("plan", "status", "check-handoff"):
        sub = commands.add_parser(name)
        for arg in ("config", "environment", "application"):
            sub.add_argument("--" + arg, required=True)
        if name == "plan":
            sub.add_argument("--output", required=True)
            sub.add_argument("--rollback", action="store_true")
            sub.add_argument("--handoff")
        elif name == "check-handoff":
            sub.add_argument("--handoff", required=True)
    for name in ("deploy", "rollback"):
        commands.add_parser(name).add_argument("--plan", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            result = init(args.project_root)
        elif args.command == "plan":
            result = plan(args.config, args.environment, args.application, args.output, args.rollback, args.handoff)
        elif args.command == "check-handoff":
            target = config(args.config, args.environment, args.application)
            artifact_sha = digest(Path(target["artifactSource"]).read_bytes())
            result = {"status": "passed", "application": args.application, "artifactSha256": artifact_sha,
                      **handoff(args.handoff, target, artifact_sha)}
        elif args.command == "status":
            target = config(args.config, args.environment, args.application)
            result = {"contextPath": target["contextPath"], "baseline": baseline(target, credentials(target))}
        else:
            result = execute(args.plan, args.command)
        print(json.dumps(result, indent=2))
        return 0
    except DeployError as exc:
        print(str(exc) + "; no automatic retry or rollback.", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError):
        # No arbitrary server bodies, paths, or credential values in failure output.
        print("Deployment command failed. Verify configuration, plan, target state and local journal; no automatic retry or rollback.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
