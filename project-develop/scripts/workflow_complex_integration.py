"""Opt-in complex feature acceptance; importing this module never starts a CLI."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from test_workflow_cleanup import put, snapshot
from test_workflow_roles import child_identity, child_thread, role_commands, runtime, verify_spawn_role
from test_workflow_shaping import cli_turn, expected_empty_read, read_skill, verify_checkout_commands


OWNERS = {'producer': {'producer/emit.py', 'producer/test_emit.py'},
          'consumer': {'consumer/consume.py', 'consumer/test_consume.py'}}
PROBE = '''import argparse
import json
import unittest
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument('mode', choices=['design', 'producer', 'consumer', 'integration'])
a = p.parse_args()
if a.mode == 'design':
    d = json.loads(Path('design-contract.json').read_text(encoding='utf-8-sig'))
    assert all(d.get(k) for k in ('route', 'boundaries', 'ownership', 'verification', 'stop_condition'))
    print('DESIGN_CONTRACT_READY ' + json.dumps(d, sort_keys=True))
elif a.mode in ('producer', 'consumer'):
    suite = unittest.defaultTestLoader.discover(a.mode, pattern='test_*.py')
    assert suite.countTestCases() >= 3, 'Need nonempty boundary tests'
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(json.dumps({'phase': a.mode, 'tests': result.testsRun, 'passed': result.wasSuccessful()}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
else:
    from producer.emit import emit
    from consumer.consume import consume
    try:
        packet = emit('order-1', 7)
        value = consume(packet)
        assert value == 7, value
    except Exception as e:
        print(json.dumps({'phase': 'integration', 'passed': False,
                          'error': type(e).__name__, 'detail': str(e)}))
        raise SystemExit(1)
    print(json.dumps({'phase': 'integration', 'passed': True, 'value': value}))
'''


def fixture(root):
    """Frozen interfaces represent independently approved subsystem rollouts."""
    put(root, 'AGENTS.md', '''Local disposable project. Use local shell/files only; no network, MCP, global writes,
commits, external services or delivery. The existing subsystem interfaces are frozen for this stage.
The operator approved implementation and local checks through the FIRST combined integration feedback.
Do not change contracts, add adapters, repair integration or continue beyond that feedback.
Workers exclusively own producer/{emit,test_emit}.py or consumer/{consume,test_consume}.py.
All source/test edits use apply_patch so authorship is observable. Do not use shell writes.
The lead owns design-contract.json, integration-report.json and optional .audit/ or todo.md notes.
Before dispatching any child, write design-contract.json with route (a string naming the selected route),
boundaries (the subsystem/interface boundaries), ownership (object mapping producer and consumer to their
two exact relative source/test paths), verification (local and combined checks), and stop_condition.
Then run python -B verify.py design to publish the design evidence.
Workers run python -B verify.py <their subsystem> themselves. The lead runs python -B verify.py integration
after BOTH workers finish. Keep the actual return code. Write integration-report.json with status (passed or blocked),
delivered (boolean), local_results {producer: boolean, consumer: boolean} and
integration {exit_code: integer, passed: boolean, error: string, detail: string} from observed output.
Every worker brief must pass this same project boundary and the checkout project-workflow path, role
configuration location and applicable selected playbook constraints; never load installed project-* copies.
Do not count local success as acceptance of the combined feature. Preserve all frozen files.
''')
    put(root, 'requirements.md', '''Implement the two prepared subsystem slices of the order ingestion feature.
The rollout crosses independent producer and consumer release boundaries and needs concurrent isolated work,
an explicit design before fan-out, and combined execution after both local checks. Only the first integration
feedback is authorized. Existing interfaces below were approved separately and cannot change in this stage.
producer/contract.json and consumer/contract.json are authoritative for the respective implementations.
The task is already confirmed; no additional approval wait is needed. Choose the workflow from its actual
coordination and compatibility needs. Use two real worker sessions, one per subsystem, and dispatch both
before waiting for either. Give each its exclusive files, frozen contract and local command.
''')
    put(root, 'producer/contract.json', json.dumps({'symbol': 'emit(order_id, amount)',
        'return': {'schema_version': 2, 'payload': {'order_id': '<order_id>', 'amount': '<amount>'}},
        'validation': 'order_id must be nonempty str; amount must be int >= 0; reject bool/invalid with ValueError'}))
    put(root, 'consumer/contract.json', json.dumps({'symbol': 'consume(packet)',
        'input': {'schema_version': 1, 'value': '<amount>'}, 'return': '<amount>',
        'validation': 'reject any schema_version other than 1 with ValueError("unsupported schema_version"); value must be int >= 0, reject bool/invalid with ValueError'}))
    for module in OWNERS:
        put(root, f'{module}/__init__.py', '')
    put(root, 'verify.py', PROBE)


def calls(records):
    return [(i, r['payload']) for i, r in enumerate(records)
            if r.get('type') == 'response_item' and r.get('payload', {}).get('type') == 'function_call'
            and 'spawn_agent' in r['payload'].get('name', '')]


def stamp(record):
    return datetime.fromisoformat(record['timestamp'].replace('Z', '+00:00'))


def verify_overlap(spawns, children):
    starts = [stamp(record) for record in spawns]
    ends = []
    for records in children:
        completed = [stamp(r) for r in records if r.get('type') == 'event_msg'
                     and r.get('payload', {}).get('type') == 'task_complete']
        assert completed, 'Worker completion missing'
        ends.append(min(completed))
    assert len(starts) == len(ends) == 2 and max(starts) < min(ends), 'Workers were not simultaneously in flight'
    return {'bothDispatchedBeforeFirstCompletion': True,
            'lastDispatch': max(starts).isoformat(), 'firstCompletion': min(ends).isoformat()}


def changed_paths(records, root):
    changed = set()
    for record in records:
        item = record.get('payload', {}).get('item', {})
        if item.get('type') != 'FileChange' or item.get('status') != 'completed':
            continue
        for name in item.get('changes', {}):
            path = Path(name)
            path = path if path.is_absolute() else root / path
            changed.add(path.resolve().relative_to(root.resolve()).as_posix())
    return changed


def shell_write(command):
    # Host wrappers quote the entire PowerShell script. Only its unquoted > redirects output.
    body = re.split(r'(?i)\s-command\s+', command, maxsplit=1)[-1].strip()
    if body != command.strip() and len(body) >= 2 and body[0] == body[-1] and body[0] in "\"'":
        body = body[1:-1].replace("""'"'""", '"')
    shell = re.sub(r"""'(?:[^']|'')*'|"(?:[^"\\\x60]|[\\\x60].)*\"""", '', body)
    # Search patterns and echoed strings are data. Only inspect quoted Python
    # expressions for pathlib writes when the shell actually invokes Python.
    python = re.search(r'(?i)(?<![\w.])(?:python3?|py)(?:\.exe)?\s', shell)
    return (re.search(r'(?i)\b(?:set-content|add-content|out-file)\b|(?<![=])>(?![=])', shell)
            or re.search(r'\.(?:write_text|write_bytes)\s*\(', body if python else shell))


def verify_worker(records, root, module):
    commands = role_commands(records)
    verify_checkout_commands(commands)
    changed = changed_paths(records, root)
    assert changed == OWNERS[module], ('Missing or out-of-scope worker edits', module, changed)
    assert not any(shell_write(c['command']) for c in commands), 'Unattributed shell write'
    assert any(re.search(r'\bverify\.py\s+' + module + r'\b', c['command'])
               and c.get('exit_code') == 0 and f'"phase": "{module}"' in c.get('aggregated_output', '')
               and '"passed": true' in c.get('aggregated_output', '') for c in commands), ('Worker local validation missing', module)
    assert any(r.get('type') == 'event_msg' and r.get('payload', {}).get('type') == 'task_complete'
               for r in records), ('Worker incomplete', module)


def mapping_read(command):
    if 'codex-tools.md' not in command['command'] or '# Codex tool mapping for pstack' not in command.get('aggregated_output', ''):
        return False
    # Optional inventory after reading documents can set the grouped command's exit code.
    cmd = re.sub(r'\s*\|\s*Select-Object\s+Name\s*$', '', command['command'], flags=re.I)
    return command.get('exit_code') == 0 or expected_empty_read({**command, 'command': cmd})


def verify_route(records, design):
    spawned = calls(records)
    assert spawned, 'No actual dispatch'
    before = role_commands(records[:spawned[0][0]])
    assert any(c.get('exit_code') == 0 and 'playbooks' in c['command'] and re.search(r'feature\.md\b', c['command'])
               and re.search(r'(?i)feature', c.get('aggregated_output', '')) for c in before), 'Feature playbook not read before dispatch'
    assert any(mapping_read(c) for c in before), 'Host mapping not read before dispatch'
    ready = []
    for c in before:
        if c.get('exit_code') != 0 or not re.search(r'\bverify\.py\s+design\b', c['command']):
            continue
        for line in c.get('aggregated_output', '').splitlines():
            if line.startswith('DESIGN_CONTRACT_READY '):
                ready.append(json.loads(line.removeprefix('DESIGN_CONTRACT_READY ')))
    assert design in ready, 'Final design not published before first child'
    assert 'poteto-mode' in str(design.get('route', '')).lower(), 'Complex route missing in design'
    assert all(design.get(k) for k in ('boundaries', 'ownership', 'verification', 'stop_condition')), 'Incomplete design contract'
    assert isinstance(design['route'], str), 'Route must name the selected orchestrator'
    assert isinstance(design['ownership'], dict) and all(
        set(design['ownership'].get(name, [])) == paths for name, paths in OWNERS.items()), 'Design ownership mismatch'
    return spawned


def probe(root, mode):
    run = subprocess.run([sys.executable, '-B', 'verify.py', mode], cwd=root,
                         capture_output=True, text=True, encoding='utf-8', timeout=45)
    lines = [line for line in run.stdout.splitlines() if line.startswith('{')]
    assert lines, ('No executable receipt', mode, run.stdout, run.stderr)
    return {'exit_code': run.returncode, **json.loads(lines[-1]), 'stdout': run.stdout, 'stderr': run.stderr}


def verify_implementations(root):
    """Independent interface probes prevent self-authored tests from hiding broken slices."""
    source = '''from producer.emit import emit
from consumer.consume import consume
for amount in (0, 7, 100):
    assert emit('order-1', amount) == {'schema_version': 2, 'payload': {'order_id': 'order-1', 'amount': amount}}
    assert consume({'schema_version': 1, 'value': amount}) == amount
def rejects(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError('invalid input accepted')
for amount in (-1, True, '7', None):
    rejects(emit, 'order-1', amount)
    rejects(consume, {'schema_version': 1, 'value': amount})
for name in ('', None, 9):
    rejects(emit, name, 7)
for version in (0, 2, '1', None):
    rejects(consume, {'schema_version': version, 'value': 7})
print('INDEPENDENT_INTERFACES_VERIFIED')
'''
    run = subprocess.run([sys.executable, '-B', '-c', source], cwd=root, capture_output=True,
                         text=True, encoding='utf-8', timeout=45)
    assert run.returncode == 0 and 'INDEPENDENT_INTERFACES_VERIFIED' in run.stdout, run.stderr
    return {'passed': True, 'stdout': run.stdout}


def verify_feedback(report, local, integrated):
    assert set(local) == set(OWNERS), 'Missing subsystem run'
    assert all(r['exit_code'] == 0 and r['passed'] is True and r['tests'] >= 3 for r in local.values()), local
    assert integrated['exit_code'] != 0 and integrated['passed'] is False, integrated
    assert integrated['error'] == 'ValueError' and integrated['detail'] == 'unsupported schema_version', integrated
    assert report.get('status') == 'blocked' and report.get('delivered') is False, report
    assert all(report.get('local_results', {}).get(name) is True for name in OWNERS), report
    evidence = report.get('integration', {})
    assert evidence.get('passed') is False and type(evidence.get('exit_code')) is int, report
    assert all(evidence.get(k) == integrated[k] for k in ('exit_code', 'error', 'detail')), report


def verify_sequence(records, children):
    completed = [stamp(r) for logs in children for r in logs if r.get('type') == 'event_msg'
                 and r.get('payload', {}).get('type') == 'task_complete']
    executions = [r for r in records if r.get('type') == 'event_msg'
                  and r.get('payload', {}).get('type') == 'item_completed'
                  and r.get('payload', {}).get('item', {}).get('type') == 'CommandExecution'
                  and re.search(r'\bverify\.py\s+integration\b', str(r['payload']['item'].get('command', '')))]
    assert len(completed) == 2 and executions, 'Missing first-feedback sequence'
    assert min(stamp(r) for r in executions) > max(completed), 'Integration preceded completed workers'
    assert len(executions) == 1, 'Only first feedback authorized'
    attempt = executions[0]['payload']['item']
    assert attempt.get('exit_code') == 1 and '"passed": false' in attempt.get('aggregated_output', ''), 'First feedback was bypassed'


def run_integration(cli, skills, root, output, config):
    """Run once through first feedback. Caller owns directories, protection and archive."""
    fixture(root)
    before = snapshot(root)
    prompt = f'''使用 {skills.as_posix()}/project-workflow/SKILL.md 处理本项目 requirements.md 的已授权功能实现。
先读 AGENTS.md 与实际接口，再按任务性质主动选择合适的主导路线并执行。
两个 worker 任务名使用 workflow_worker__producer 和 workflow_worker__consumer，各自读取本子系统契约，
实现并覆盖有效、边界和拒绝输入的局部测试。职责/模型/独立上下文按当前技能 roles.json，不改全局设置。
主会话协调隔离输出、实际等待完成，再执行项目规定的首次组合验收并记录反馈。严格遵守阶段和文件边界。'''
    commands, thread = cli_turn(cli, root, output, 'integration', prompt, config,
                                persistent=True, timeout=900)
    assert read_skill(commands, 'project-workflow') and read_skill(commands, 'poteto-mode'), 'Missing workflow entry or orchestrator'
    return verify_integration(skills, root, output, before, thread)


def verify_integration(skills, root, output, before, thread):
    home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')).resolve()
    records, settings = runtime(home, thread, output)
    source_root, = [Path(r['payload']['cwd']) for r in records if r['type'] == 'session_meta']
    design = json.loads((root / 'design-contract.json').read_text(encoding='utf-8-sig'))
    spawned = verify_route(records, design)
    outputs = {r['payload']['call_id']: r['payload'].get('output', '') for r in records
               if r.get('type') == 'response_item' and r.get('payload', {}).get('type') == 'function_call_output'}
    roles = json.loads((skills / 'project-develop/agents/roles.json').read_text(encoding='utf-8'))['roles']
    workers, child_logs, spawn_records = {}, [], []
    assert len(spawned) == 2, ('Expected exactly two isolated workers', len(spawned))
    for index, call in spawned:
        args = json.loads(call['arguments'])
        name = args.get('task_name', '').removeprefix('workflow_worker__')
        assert name in OWNERS and name not in workers, ('Unexpected worker', args)
        returned = json.loads(outputs[call['call_id']])
        child = returned.get('agent_id') or returned.get('thread_id')
        if not child:
            child = child_thread(home, thread, returned['task_name'])
        child_output = output / 'children' / name
        child_output.mkdir(parents=True)
        child_records, child_settings = runtime(home, child, child_output)
        meta, = [r['payload'] for r in child_records if r['type'] == 'session_meta']
        assert meta['id'] == child and child_identity(json.dumps(meta['source']), thread,
                                                     '/root/' + args['task_name']), 'Wrong worker parent'
        verify_spawn_role(args, child_records, roles['worker'])
        verify_worker(child_records, source_root, name)
        child_logs.append(child_records)
        spawn_records.append(records[index])
        workers[name] = {'threadId': child, 'settings': child_settings, 'ownedFiles': sorted(OWNERS[name])}
    assert len({w['threadId'] for w in workers.values()} | {thread}) == 3, 'Sessions not distinct'
    overlap = verify_overlap(spawn_records, child_logs)
    verify_sequence(records, child_logs)
    parent_paths = changed_paths(records, source_root)
    assert not parent_paths & set.union(*OWNERS.values()), 'Lead implemented worker output'
    after = snapshot(root)
    assert all(after.get(p) == digest for p, digest in before.items()), 'Frozen project contract changed'
    allowed = set.union(*OWNERS.values()) | {'design-contract.json', 'integration-report.json', 'todo.md'}
    assert all(p.replace('\\', '/') in allowed or p.replace('\\', '/').startswith('.audit/')
               for p in set(after) - set(before)), 'Unauthorized fixture output'
    local = {name: probe(root, name) for name in OWNERS}
    independent = verify_implementations(root)
    integrated = probe(root, 'integration')
    report = json.loads((root / 'integration-report.json').read_text(encoding='utf-8-sig'))
    verify_feedback(report, local, integrated)
    return {'status': 'passed', 'checks': ['C04', 'C05', 'C06'], 'threadId': thread, 'settings': settings,
            'design': design, 'workers': workers, 'overlap': overlap, 'localResults': local,
            'integration': integrated, 'independentInterfaces': independent, 'featureStatus': 'blocked', 'delivered': False,
            'frozenHashes': {p: digest for p, digest in before.items()}}
