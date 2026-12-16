"""Run a user-authorized test command locally. No model or shell interprets the log."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

from review_policy import Blocked


def test_counts(output):
    """Accept one complete suite summary. Unknown, partial or contradictory output stays pending."""
    text = re.sub(r'\x1b\[[0-9;]*m', '', output)
    if re.search(r'(?im)^\s*(?:FAILED\b|FAIL[: ]|ERROR[: ]|not ok\b|BUILD FAILURE)|'
                 r'\b[1-9]\d* (?:failed|errors?|failures?|xpassed)\b|'
                 r'\b(?:failures?|errors?|cancelled|fail)\s*[:= ]\s*[1-9]', text):
        raise Blocked('Test output reports failures or errors')
    unittest = re.findall(r'(?m)^Ran (\d+) tests? in [\d.]+s\s+OK(?: \(skipped=(\d+)\))?\s*\Z', text)
    pytest = re.findall(r'(?m)^[= ]*(\d+) passed(?:, (\d+) skipped)? in [\d.]+s[= ]*\s*\Z', text)
    pairs = re.findall(r'(?m)^[#ℹ] (tests|pass|fail|cancelled|skipped|todo) (\d+)\s*$', text)
    node = dict(pairs)
    if unittest and len(re.findall(r'(?m)^Ran \d+ tests? in ', text)) == 1:
        total, skipped = unittest[0]
        passed = int(total) - int(skipped or 0)
    elif pytest:
        passed, skipped = pytest[0]
        passed = int(passed)
    elif (len(pairs) == len(node) and node.keys() == {'tests', 'pass', 'fail', 'cancelled', 'skipped', 'todo'}
          and node['fail'] == node['cancelled'] == node['todo'] == '0'
          and int(node['tests']) == int(node['pass']) + int(node['skipped'])):
        passed, skipped = int(node['pass']), node['skipped']
    else:
        raise Blocked('No supported complete test summary')
    if not passed or int(skipped or 0):
        raise Blocked('Empty or skipped tests require verification')
    return dict(total=passed, passed=passed, failed=0, skipped=0)


def output_path(root, name):
    path = (root / name).resolve()
    if (path.relative_to(root).as_posix() != name or not path.parent.is_dir()
            or path.exists() or (root / name).is_symlink()):
        raise Blocked('Use a new project-relative path in an existing test artifact directory')
    return path


def run_tests(root, log_name, command, timeout):
    if not command or not command[0]:
        raise Blocked('Provide an explicit authorized test command with --run')
    exe = Path(command[0]).stem.lower()
    args = command[1:]
    if args[:1] == ['-B']:
        args = args[1:]
    python = re.fullmatch(r'(?:python[0-9.]*|py)', Path(command[0]).name.lower().removesuffix('.exe'))
    if not ((python and args[:2] in (['-m', 'unittest'], ['-m', 'pytest']))
            or exe == 'pytest' or (exe == 'node' and args[:1] == ['--test'])):
        raise Blocked('Use python -m unittest, python -m pytest, pytest or node --test')
    log = output_path(root, log_name)
    with log.open('xb') as stream:
        run = subprocess.run(command, cwd=root, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
    if run.returncode:
        raise Blocked(f'Tests exited {run.returncode}. See {log_name}')
    raw = log.read_bytes()
    counts = test_counts(raw.decode('utf-8', errors='replace'))
    return dict(status='passed', command=json.dumps(command, ensure_ascii=False), exitCode=run.returncode,
                counts=counts, log=log_name, sha256=hashlib.sha256(raw).hexdigest())
