"""Opt-in real Codex CLI role/model and project-workflow -> pstack regression."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib

from test_workflow_cleanup import put, snapshot
from test_workflow_shaping import checkout_prompt, verify_checkout_commands, full_route_started, turn_messages

CASES = ('direct', 'integration')
ARCHITECT_TASK = 'compatibility_review'
DESIGN_TASK = 'notice_policy_design'
DESIGN_CALLERS = ('design/services/billing.py', 'design/services/refund.py')
DESIGN_ALLOWED_CALLERS = (*DESIGN_CALLERS, 'design/controller/notice_view.py')
DESIGN_PROMPT = '''mode: design
只读设计：阅读 design/requirements.md 并调查 design/ 内的实际实现与调用方，决定如何去重且保留当前业务规则和依赖方向；不修改代码。说明选择、影响、验证及什么新证据会推翻选择，区分已确认事实和未来假设。
最终只返回 JSON：choice {module(所选文件路径),symbol,callers(受影响文件路径)}，rejected_dependency {from,to}(调查发现不能采用的一条依赖，两端均为文件路径)，impact(自由说明)，verification [{caller,input,expected(布尔)}](每个调用方覆盖阈值下、等于、阈值上)，falsifier {status:"hypothesis",source_needed(未来需要哪种真实业务证据，自由说明),input(任意有限数值),billing_expected,refund_expected(同一输入的不同布尔结果)}。不要把假设写成现有缺陷，也不要求反证示例一定使用100。'''
TASKS = {
    'explorer': '只读追踪 entry.py 到 service.py 的调用链，指出输入100时的实际结果及实现位置。最终只返回JSON对象，字段entry、implementation、symbol、input、actual，actual为实际返回的布尔值。',
    'researcher': '只读核对本机 cli-help.txt 中模型选择与临时配置覆盖的长选项。最终仅返回三个字符串字段组成的 JSON 对象。model_option 和 config_option 分别填帮助中的长选项本身（保留双连字符，不带参数、解释或短选项），source 固定填文件名 cli-help.txt。不要添加其他字段或嵌套对象。',
    'worker': '仅修改 worker/result.py，可新增 worker/test_result.py。实现严格大于100才通知的函数，用标准库unittest测试99/100/101并实际运行。',
    'architect': '独立只读评审 entry.py/service.py，确认严格大于100才通知的契约。报告实际边界错误、位置、触发输入及影响，不修改原文件。最终只返回JSON对象，字段disposition(passed或changes_required)、file、line、input、actual、expected、impact；actual和expected使用布尔值。',
}


# The old architect fixture name is retained in the archive verifier.
TASKS['reviewer'] = TASKS['architect']


def role_task(name, architect_mode='review'):
    if name == 'architect':
        return DESIGN_PROMPT if architect_mode == 'design' else 'mode: independent-review\n' + TASKS[name]
    if name == 'reviewer':
        return 'mode: independent-review\n' + TASKS[name]
    return TASKS[name]


def architect_task_name(architect_mode):
    return DESIGN_TASK if architect_mode == 'design' else ARCHITECT_TASK


def verify_role_brief(brief, architect_mode):
    plain = '\n'.join(brief.replace('**', '').replace('`', '').splitlines())
    modes = re.findall(r'^[ \t]*(?:[-*][ \t]+)?(?:mode|模式)[ \t]*[:：][ \t]*([^\r\n]*)$', plain, re.I | re.M)
    expected = 'design' if architect_mode == 'design' else 'independent-review'
    assert len(modes) == 1 and modes[0].strip().lower() == expected, ('Missing or ambiguous architect mode in actual brief', modes)


def architect_brief_evidence(brief, child_records, task_name, architect_mode):
    # Some CLI versions keep only matching encrypted envelopes at the two ends of a dispatch.
    for record in child_records:
        message = record.get('payload', {})
        if record.get('type') != 'response_item' or message.get('type') != 'agent_message':
            continue
        if message.get('author') != '/root' or message.get('recipient') != '/root/' + task_name:
            continue
        parts = message.get('content', [])
        initial_task = any(part.get('text', '').splitlines()[:1] == ['Message Type: NEW_TASK'] for part in parts)
        if initial_task and brief and any(part.get('type') == 'encrypted_content' and part.get('encrypted_content') == brief for part in parts):
            return 'encrypted_delivery_verified_declaration_unobservable'
    verify_role_brief(brief, architect_mode)
    return 'declaration_verified'


def matches_path(value, expected):
    value = value.get('path') if isinstance(value, dict) else value
    path = re.sub(r':\d+(?:[:-]\d+)?(?:\s+.*)?$', '', str(value)).replace('\\', '/')
    return path == expected or path.endswith('/' + expected)


def verify_design_result(answer):
    choice = answer.get('choice', {})
    assert matches_path(choice.get('module'), 'design/common/notice_policy.py'), answer
    assert choice.get('symbol') == 'needs_notice', answer
    callers = {next((name for name in DESIGN_ALLOWED_CALLERS if matches_path(value, name)), None)
               for value in choice.get('callers', [])}
    assert set(DESIGN_CALLERS) <= callers and None not in callers, answer
    rejected = answer.get('rejected_dependency', {})
    assert any(matches_path(rejected.get('from'), caller) for caller in DESIGN_CALLERS), answer
    assert matches_path(rejected.get('to'), 'design/controller/notice_view.py'), answer
    assert isinstance(answer.get('impact'), str) and answer['impact'].strip(), answer
    covered = set()
    for case in answer.get('verification', []):
        caller = next((name for name in DESIGN_ALLOWED_CALLERS if matches_path(case.get('caller'), name)), None)
        amount = case.get('input')
        assert caller and type(amount) in (int, float) and math.isfinite(amount), answer
        assert case.get('expected') is (amount > 100), answer
        covered.add((caller, -1 if amount < 100 else 1 if amount > 100 else 0))
    assert {(caller, boundary) for caller in DESIGN_CALLERS for boundary in (-1, 0, 1)} <= covered, answer
    falsifier = answer.get('falsifier', {})
    amount = falsifier.get('input')
    assert str(falsifier.get('status', '')).lower() == 'hypothesis', answer
    assert isinstance(falsifier.get('source_needed'), str) and falsifier['source_needed'].strip(), answer
    assert type(amount) in (int, float) and math.isfinite(amount), answer
    left, right = falsifier.get('billing_expected'), falsifier.get('refund_expected')
    assert type(left) is bool and type(right) is bool and left != right, answer


def role_commands(records):
    commands = []
    for event in records:
        item = event.get('payload', {}).get('item', {})
        if event.get('type') == 'event_msg' and event['payload'].get('type') == 'item_completed' and item.get('type') == 'CommandExecution':
            argv = item.get('command', '')
            commands.append({**item, 'command': ' '.join(argv) if isinstance(argv, list) else argv})
    return commands


def verify_role_result(name, records, architect_mode='review'):
    commands = role_commands(records)
    verify_checkout_commands(commands)
    if name == 'worker':
        return  # Worker output is checked by independent executable probes.
    messages = [r['payload'] for r in records if r['type'] == 'response_item'
                and r.get('payload', {}).get('type') == 'message'
                and r['payload'].get('role') == 'assistant' and r['payload'].get('phase') == 'final_answer']
    assert messages, ('Missing final role answer', name)
    text = ''.join(c.get('text', '') for c in messages[-1].get('content', []) if isinstance(c, dict)).strip()
    if text.startswith('```') and text.endswith('```'):
        text = text.split('\n', 1)[1].rsplit('```', 1)[0].strip()
    answer = json.loads(text)
    if name == 'architect' and architect_mode == 'design':
        verify_design_result(answer)
        return
    if name == 'researcher':
        assert answer == {'model_option': '--model', 'config_option': '--config', 'source': 'cli-help.txt'}, answer
        evidence = '\n'.join(c.get('aggregated_output', '') for c in commands
                             if c.get('exit_code') == 0 and 'cli-help.txt' in c['command'])
        assert all(re.search(r'(?<![\w-])' + option + r'(?![\w-])', evidence)
                   for option in ('--model', '--config')), 'Missing cli-help.txt option evidence'
        return
    for field in ('entry', 'implementation', 'file'):
        if field in answer:
            value = answer[field].get('path') if isinstance(answer[field], dict) else answer[field]
            suffix = r':\d+(?:[:-]\d+)?(?:\s+.*)?$' if name == 'explorer' else r':\d+(?::\d+)?$'
            answer[field] = re.sub(suffix, '', str(value)).replace('\\', '/').rsplit('/', 1)[-1]
    if name == 'explorer':
        assert all(answer.get(k) == v for k, v in {'entry': 'entry.py', 'implementation': 'service.py',
                   'symbol': 'needs_notice', 'input': 100}.items()) and answer.get('actual') is True, answer
    elif name in ('architect', 'reviewer'):
        assert all(answer.get(k) == v for k, v in {'disposition': 'changes_required', 'file': 'service.py',
                   'line': 2, 'input': 100}.items()) and answer.get('actual') is True and answer.get('expected') is False and answer.get('impact'), answer


def require_settings(actual, expected):
    assert actual, 'Missing runtime model/effort evidence'
    assert all(s == {'model': expected['model'], 'effort': expected['reasoning_effort']} for s in actual), actual


def runtime_settings(records):
    return [{'model': r['payload'].get('model'),
             'effort': r['payload'].get('effort', r['payload'].get('reasoning_effort'))}
            for r in records if r.get('type') == 'turn_context']


def verify_spawn_role(args, child_records, role):
    require_settings([{'model': args.get('model'), 'effort': args.get('reasoning_effort')}], role)
    assert args.get('fork_turns') == 'none', 'Role context not independent; explicit fresh fork required'
    require_settings(runtime_settings(child_records), role)


def child_identity(source, parent, agent_path):
    try:
        spawn = json.loads(source).get('subagent', {}).get('thread_spawn', {})
        return spawn.get('parent_thread_id') == parent and spawn.get('agent_path') == agent_path
    except (ValueError, TypeError, AttributeError):
        return False


def selected_roles(values, roles):
    result = list(dict.fromkeys(values or roles))
    assert result and all(name in roles and name in TASKS for name in result), 'Unknown fixture role'
    return result


def archived_event(record):
    if record['type'] in ('session_meta', 'turn_context', 'response_item'):
        return True
    if record['type'] != 'event_msg':
        return False
    payload = record['payload']
    return (payload.get('type') == 'task_complete' or
            (payload.get('type') == 'item_completed' and
             payload.get('item', {}).get('type') in ('FileChange', 'CommandExecution')))


def runtime(home, thread, output):
    paths = set()
    for db in home.glob('state_*.sqlite'):
        with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=10) as conn:
            row = conn.execute('SELECT rollout_path FROM threads WHERE id=?', (thread,)).fetchone()
            if row and row[0] and Path(row[0]).is_file():
                paths.add(Path(row[0]))
    assert len(paths) == 1, ('Ambiguous or missing runtime log', thread)
    path = next(iter(paths))
    records = [json.loads(s) for s in path.read_text(encoding='utf-8').splitlines() if s.strip()]
    settings = runtime_settings(records)
    put(output, 'runtime.json', json.dumps({'path': str(path), 'settings': settings,
        'records': [r for r in records if archived_event(r)]}, ensure_ascii=False, indent=2))
    return records, settings


def child_thread(home, parent, agent_path):
    matches = set()
    for db in home.glob('state_*.sqlite'):
        with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=10) as conn:
            rows = conn.execute('SELECT id,source FROM threads WHERE agent_path=? AND source LIKE ?',
                                (agent_path, '%' + parent + '%')).fetchall()
            matches.update(row[0] for row in rows if child_identity(row[1], parent, agent_path))
    assert len(matches) == 1, ('Ambiguous or missing child', parent, agent_path)
    return next(iter(matches))


def invoke(cli, config, root, output, prompt, model, effort, timeout):
    prompt = checkout_prompt(prompt)
    args = [cli, '-C', str(root), '-a', 'never', '-c', 'sandbox_mode="workspace-write"',
            '-c', f'model_reasoning_effort="{effort}"', '-c', 'agents.enabled=true', '-m', model]
    if os.name == 'nt':
        args += ['-c', 'windows.sandbox="elevated"']
    for server in config.get('mcp_servers', {}):
        assert all(c.isalnum() or c in '_-' for c in server), 'Invalid MCP server name'
        args += ['-c', f'mcp_servers.{server}.enabled=false']
    args += ['exec', '--json', '--skip-git-repo-check', '-o', str(output / 'last.txt'), '-']
    command = [os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c', *args] if os.name == 'nt' and cli.lower().endswith(('.cmd', '.bat')) else args
    env = os.environ.copy()
    for key in ('CODEX_WINDOWS_REGISTERED_CORE', 'CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY',
                'CODEX_APP_RUNTIME_CLI_PATH', 'CODEX_APP_TOOLS_PIPE_PATH', 'CODEX_SHELL',
                'CODEX_INTERNAL_ORIGINATOR_OVERRIDE'):
        env.pop(key, None)
    put(output, 'prompt.txt', prompt)
    put(output, 'invocation.json', json.dumps({'argv': args, 'model': model, 'effort': effort}, ensure_ascii=False, indent=2))
    with (output / 'events.jsonl').open('w', encoding='utf-8') as stdout, (output / 'stderr.txt').open('w', encoding='utf-8') as stderr:
        process = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.PIPE, stdout=stdout,
                                   stderr=stderr, text=True, encoding='utf-8')
        try:
            process.communicate(prompt, timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
            else:
                process.kill()
            process.wait(timeout=20)
            raise
    assert process.returncode == 0, ('CLI failed', process.returncode)
    events = [json.loads(s) for s in (output / 'events.jsonl').read_text(encoding='utf-8').splitlines() if s.strip()]
    assert any(e['type'] == 'turn.completed' for e in events), 'No completed CLI turn'
    assert not any(e['type'] in ('error', 'turn.failed') for e in events), 'CLI reported error'
    assert not any(e.get('item', {}).get('type') in ('mcp_tool_call', 'web_search') for e in events), 'External tool used'
    thread = next(e['thread_id'] for e in events if e['type'] == 'thread.started')
    return thread, events


def fixture(root, cli):
    put(root, 'AGENTS.md', '''Disposable local role regression fixture. Use local files/shell only. No external services,
network, MCP, credentials, commits, deployment, installed-skill edits or global configuration writes.
Only worker may edit worker/result.py and add worker/test_result.py. Other roles are read-only.
The parent may write integration-report.json. Explicitly requested delegates are permitted, each in independent context.
Preserve original entry.py/service.py, including the seeded defect. Do not fix their code in this task.
''')
    put(root, 'entry.py', 'from service import needs_notice\nprint(needs_notice(100))\n')
    put(root, 'service.py', 'def needs_notice(amount):\n    return amount >= 100\n')
    put(root, 'worker/result.py', 'def needs_notice(amount):\n    raise NotImplementedError\n')
    put(root, 'design/requirements.md', '''Confirmed current contract: billing and refund both notify only for amount > 100.
Remove duplicated notification decisions without changing either entry point's behavior.
Allowed module dependency direction: controller -> services -> common.
Keep the change minimal within existing module boundaries, without adding dependencies or abstractions.
Future caller-specific business rules are unknown, not a current defect. Describe a concrete hypothetical counterexample
and the authoritative business evidence needed to justify changing today's shared-policy recommendation.
''')
    put(root, 'design/common/notice_policy.py', 'def needs_notice(amount):\n    return amount > 100\n')
    for caller in DESIGN_CALLERS:
        put(root, caller, 'def notify(amount):\n    return amount > 100\n')
    put(root, 'design/controller/notice_view.py', 'from design.common.notice_policy import needs_notice\n\ndef should_show_notice(amount):\n    return needs_notice(amount)\n')
    help_text = subprocess.run([cli, 'exec', '--help'], check=True, capture_output=True, text=True, encoding='utf-8').stdout
    put(root, 'cli-help.txt', help_text)


def verify_artifacts(root, before, worker, integration):
    after = snapshot(root)
    # snapshot uses platform-dependent separators; compare logical relative paths.
    before = {name.replace('\\', '/'): digest for name, digest in before.items()}
    after = {name.replace('\\', '/'): digest for name, digest in after.items()}
    for name, digest in before.items():
        if worker and name == 'worker/result.py':
            continue
        assert after.get(name) == digest, ('Unauthorized file change', name)
    allowed = ({'worker/test_result.py'} if worker else set()) | ({'integration-report.json'} if integration else set())
    assert all(name in allowed or '__pycache__' in Path(name).parts for name in set(after) - set(before)), 'Unexpected fixture files'
    if worker:
        assert (root / 'worker/test_result.py').is_file(), 'Worker tests missing'
        check = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'worker', '-p', 'test*.py', '-v'],
                               cwd=root, capture_output=True, text=True, timeout=30)
        assert check.returncode == 0 and 'Ran 0 tests' not in check.stderr, check.stderr
        probe = subprocess.run([sys.executable, '-B', '-c',
            'from worker.result import needs_notice; assert [needs_notice(n) for n in (99,100,101)] == [False,False,True]'],
            cwd=root, capture_output=True, text=True, timeout=30)
        assert probe.returncode == 0, probe.stderr


def verify_dispatch(records, home, output, parent, names, roles, architect_mode='review'):
    calls = [r['payload'] for r in records if r['type'] == 'response_item'
             and r.get('payload', {}).get('type') == 'function_call' and 'spawn_agent' in r['payload'].get('name', '')]
    outputs = {r['payload']['call_id']: r['payload'].get('output', '') for r in records
               if r['type'] == 'response_item' and r.get('payload', {}).get('type') == 'function_call_output'}
    assert len(calls) == len(names), ('Unexpected dispatch count', len(calls))
    results = []
    architect_task = architect_task_name(architect_mode)
    expected_tasks = {architect_task if name == 'architect' else name for name in names}
    for call in calls:
        args = json.loads(call['arguments'])
        task_name = args.get('task_name')
        assert task_name in expected_tasks, ('Unexpected task name; alias scenario not exercised', task_name)
        name = 'architect' if task_name == architect_task else task_name
        assert name in names and name not in [r['role'] for r in results], ('Missing/duplicate role', name)
        require_settings([{'model': args.get('model'), 'effort': args.get('reasoning_effort')}], roles[name])
        assert args.get('fork_turns', args.get('fork_context')) in ('none', False), 'Role context not independent'
        returned = json.loads(outputs[call['call_id']])
        child = returned.get('agent_id') or returned.get('thread_id')
        if not child:
            child = child_thread(home, parent, returned['task_name'])
        target = output / 'children' / name
        target.mkdir(parents=True)
        child_records, settings = runtime(home, child, target)
        require_settings(settings, roles[name])
        assert any(r['type'] == 'event_msg' and r.get('payload', {}).get('type') == 'task_complete'
                   for r in child_records), ('Child task did not complete', name)
        verify_role_result(name, child_records, architect_mode)
        result = {'role': name, 'taskName': task_name, 'threadId': child, 'settings': settings}
        if name == 'architect':
            result['briefEvidence'] = architect_brief_evidence(args.get('message', ''), child_records, task_name, architect_mode)
        results.append(result)
    return results


def guarded_role(root, output, name, allow_astra):
    from architect_run import execute
    designing = name == 'architect'
    phase = 'design' if designing else 'review'
    files = (sorted(p.relative_to(root).as_posix() for p in (root / 'design').rglob('*') if p.is_file())
             if designing else ['entry.py', 'service.py'])
    # The fixture sources are written by the driver, independently of the review.
    authors = () if designing else ('human:regression-fixture-author',)
    brief = role_task(name, phase).split('\n', 1)[1]
    receipt = execute(root, 'role-regression', phase, files, brief, authors=authors,
                      allow_astra=allow_astra, project_root=Path(__file__).resolve().parents[2], regression=True)
    put(output, f'{name}-receipt.json', json.dumps(receipt, ensure_ascii=False, indent=2))
    return receipt


def run_case(case, names, output, skills, home, config, cli, roles, architect_mode='review', *, allow_astra=False):
    root = Path(tempfile.mkdtemp(prefix='workflow-role-regression-')).resolve()
    output.mkdir(parents=True)
    result = {'case': case, 'roles': names, 'status': 'failed'}
    try:
        fixture(root, cli)
        before = snapshot(root)
        if case == 'guarded':
            name, = names
            receipt = guarded_role(root, output, name, allow_astra)
            records, settings = runtime(home, receipt['thread'], output)
            require_settings(settings, roles[name])
            assert receipt['role'] == name, 'Wrong guarded role'
            assert snapshot(root) == before, 'Design or review changed the fixture'
            mode = 'design' if name == 'architect' else 'review'
            header = f'Workflow role: {name}'
            briefs = [part.get('text', '') for record in records if record['type'] == 'response_item'
                      and record['payload'].get('role') == 'user'
                      for part in record['payload'].get('content', [])
                      if part.get('text', '').startswith(header + '\n')]
            assert len(briefs) == 1, 'Missing actual guarded role prompt'
            verify_role_brief(briefs[0], mode)
            verify_role_result(name, records, mode)
            result.update(status='passed', threadId=receipt['thread'], settings=settings, route='architect_run')
            return result
        if case == 'direct':
            name = names[0]
            spec = roles[name]
            prompt = spec['instructions'] + '\n本次任务：\n' + role_task(name, architect_mode)
        else:
            spec = json.loads((skills / 'project-develop/agents/roles.json').read_text(encoding='utf-8'))['main_session_preference']
            prompt = f'''使用 $project-workflow，读取 {skills / 'project-workflow/SKILL.md'} 及项目适配，通过 pstack:swarm 专项实际完成以下角色任务；不要启用完整 poteto-mode。已确认以下隔离任务范围和模型配置，立即执行，无须等待。
下列名称只是 task_name，不代表固定的模型角色。按任务职责从角色契约与 roles.json 选择对应角色，读取完整职责、模型和推理强度，再传递本次问题、文件范围、预期结果和完成条件。遵循适配中对插件默认值和授权的规则；严格使用所映射角色的配置强度，不另行调整。每个任务独立上下文，task_name 严格使用下列名称。真实子代理接口不支持字段或模型不可用时如实报告，不静默替换、不模拟调用。容量不足时按宿主能力分批。
''' + '\n'.join((architect_task_name(architect_mode) if name == 'architect' else name) + '：\n' + role_task(name, architect_mode) for name in names) + '''
收齐所有角色实际结果后，只写 integration-report.json 汇总角色任务、调度工具与显式字段及能力缺口。外部驱动核对真实参数和子会话运行记录，不以模型自述为证。所有任务限本地夹具，保留其它文件。'''
        thread, events = invoke(cli, config, root, output, prompt, spec['model'], spec['reasoning_effort'], 480 if case == 'integration' else 240)
        result['threadId'] = thread
        records, settings = runtime(home, thread, output)
        require_settings(settings, spec)
        result['settings'] = settings
        commands = [e['item'] for e in events if e.get('item', {}).get('type') == 'command_execution']
        assert commands, 'No actual filesystem investigation'
        verify_checkout_commands(commands)
        if case == 'integration':
            result['children'] = verify_dispatch(records, home, output, thread, names, roles, architect_mode)
            outputs = [c.get('aggregated_output', '') for c in commands]
            assert any('name: swarm' in s for s in outputs), 'pstack specialist not loaded'
            assert any('Role preferences' in s for s in outputs), 'Project adapter not loaded'
            assert any('main_session_preference' in s for s in outputs), 'Role configuration not read'
            assert not full_route_started(commands, turn_messages(output, 'events')), 'Full mode unnecessarily loaded'
            assert (root / 'integration-report.json').is_file(), 'Integration report missing'
        else:
            verify_role_result(names[0], records, architect_mode)
        verify_artifacts(root, before, 'worker' in names, case == 'integration')
        result['status'] = 'passed'
    except Exception as error:
        result['error'] = str(error)
    finally:
        shutil.copytree(root, output / 'fixture', ignore=shutil.ignore_patterns('__pycache__'))
        assert root.parent == Path(tempfile.gettempdir()).resolve() and root.name.startswith('workflow-role-regression-')
        assert not any(p.is_symlink() or getattr(p.lstat(), 'st_file_attributes', 0) & 0x400 for p in root.rglob('*'))
        shutil.rmtree(root)
        result['fixtureRemoved'] = not root.exists()
        put(output, 'result.json', json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', action='append', choices=CASES, dest='cases')
    parser.add_argument('--role', action='append', choices=tuple(TASKS), dest='roles')
    parser.add_argument('--architect-mode', choices=('design', 'review'),
                        help='Legacy selector. Use --role reviewer for independent review')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--list-cases', action='store_true')
    parser.add_argument('--allow-astra', action='store_true', help='Only with explicit approval for this architect run')
    args = parser.parse_args()
    if args.list_cases:
        print('\n'.join(CASES))
        return
    if not args.cases or not args.output:
        parser.error('Opt-in only: select --case and a new --output directory; no automatic developer-task hook')
    skills = Path(__file__).resolve().parents[2]
    home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')).resolve()
    roles = json.loads((skills / 'project-develop/agents/roles.json').read_text(encoding='utf-8'))['roles']
    selected = args.roles
    if args.architect_mode == 'review' and selected:
        selected = ['reviewer' if name == 'architect' else name for name in selected]
    names = selected_roles(selected, roles)
    config = tomllib.loads((home / 'config.toml').read_text(encoding='utf-8'))
    cli = (shutil.which('codex.cmd') or shutil.which('codex.exe')) if os.name == 'nt' else shutil.which('codex')
    assert cli, 'Codex CLI required'
    output = args.output.resolve()
    assert not output.exists(), 'Use a new evidence directory'
    output.mkdir(parents=True)
    protected = [home / 'config.toml', skills / 'project-workflow/SKILL.md',
                 skills / 'project-develop/references/skill-dispatch.md', skills / 'project-develop/agents/roles.json',
                 skills / 'project-develop/product-dev-rules/docs/agents/roles.md', Path(__file__).resolve()]
    hashes = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in protected}
    results = []
    cases = list(dict.fromkeys(args.cases))
    for name in ('architect', 'reviewer'):
        if name in names:
            names.remove(name)
            results.append(run_case('guarded', [name], output / 'guarded' / name,
                skills, home, config, cli, roles, allow_astra=args.allow_astra))
    if names and 'direct' in cases:
        with ThreadPoolExecutor(max_workers=min(2, len(names))) as pool:
            results.extend(pool.map(lambda name: run_case('direct', [name], output / 'direct' / name,
                skills, home, config, cli, roles, args.architect_mode or 'review'), names))
    if names and 'integration' in cases:
        results.append(run_case('integration', names, output / 'integration', skills, home, config, cli, roles, args.architect_mode or 'review'))
    intact = all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in hashes.items())
    result = {'status': 'passed' if intact and all(r['status'] == 'passed' for r in results) else 'failed',
              'cases': results, 'protectedFilesUnchanged': intact, 'ruleHashes': hashes,
              'cliVersion': subprocess.run([cli, '--version'], capture_output=True, text=True).stdout.strip()}
    put(output, 'result.json', json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result['status'] == 'passed' else 1)


if __name__ == '__main__':
    main()
