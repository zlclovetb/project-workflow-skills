"""Exercise installed shaping skills with real Codex CLI turns in isolated workspaces."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib

from test_workflow_cleanup import put, snapshot


_records_spec = importlib.util.spec_from_file_location('workflow_acceptance_records',
    Path(__file__).resolve().parents[2] / 'project-workflow/scripts/acceptance_records.py')
_records = importlib.util.module_from_spec(_records_spec)
_records_spec.loader.exec_module(_records)


def skill_file(root, relative):
    """Only external skills may come from the host. Never mask missing checkout files."""
    local = root / relative
    if local.is_file() or relative.startswith(('project-workflow/', 'project-develop/', 'project-deploy/')):
        return local
    for folder in (Path.home() / '.agents', Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))):
        candidate = folder / 'skills' / relative
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f'External skill unavailable: {relative}')


def cli_model(config):
    return os.environ.get('WORKFLOW_TEST_MODEL') or config.get('model', 'default')


def expected_empty_read(item):
    command = item.get('command', '')
    output = item.get('aggregated_output', '')
    # Source documents can contain words such as "Exception:"; use shell diagnostics, not prose.
    errors = r'(?im)^(?:rg:|fatal:|Traceback \(most recent call last\):|Failed to create unified exec|(?:Get-Content|Get-ChildItem|Set-Content|Remove-Item|Move-Item|Copy-Item):)'
    optional_inventory = re.search(r'(?:^|;)\s*Get-ChildItem\s+[^;]*-ErrorAction\s+SilentlyContinue[\s\x27\x22]*$', command)
    empty_search = re.search(r'(?:^|;)\s*rg\s', command)
    writes = re.search(r'(?:^|;)\s*(?:Set-Content|Remove-Item|Move-Item|Copy-Item|throw)\b', command, re.I)
    return item.get('exit_code') == 1 and bool(optional_inventory or empty_search) and not writes and not re.search(errors, output)


def checkout_prompt(prompt):
    root = Path(__file__).resolve().parents[2].as_posix()
    return (f'本轮验证仓库检出版本。若需读取 project-workflow、project-develop 或 project-deploy，'
            f'只能使用 {root}/ 下的对应目录，所有相对链接从引用文件所在目录解析。'
            '不要从个人安装目录或其他副本加载这三个技能，也不要修改技能。其他外部技能按宿主目录读取。\n'
            + prompt)


def verify_checkout_commands(commands):
    for item in commands:
        command = re.sub(r'\\+', '/', item.get('command', '')).lower()
        if re.search(r'(?:[.](?:agents|codex)|codex_home[}%]?)/skills/project-(?:workflow|develop|deploy)(?:/|\b)', command):
            raise AssertionError('CLI referenced an installed project skill instead of the checkout')


def cli_turn(cli, root, output, label, prompt, config, thread=None, persistent=False,
             sandbox='workspace-write', schema=None, git_write=False, require_commands=True, timeout=240):
    args = ['-C', str(root), '-a', 'never', '-c', f'sandbox_mode="{sandbox}"']
    if model := os.environ.get('WORKFLOW_TEST_MODEL'):
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]*', model):
            raise ValueError('Invalid WORKFLOW_TEST_MODEL')
        args += ['-m', model]
        put(output, f'{label}.model.txt', model)
    if os.name == 'nt':
        args += ['-c', 'windows.sandbox=elevated']
    args += ['-c', 'mcp_servers={}']
    if git_write:
        git_dir = (root / '.git').resolve()
        assert sandbox == 'workspace-write' and git_dir.parent == root.resolve() and git_dir.is_dir()
        args += ['--add-dir', str(git_dir)]
    args += ['exec'] + (['resume', thread] if thread else [])
    if not persistent:
        args += ['--ephemeral']
    args += ['--json', '--skip-git-repo-check', '-o', str(output / f'{label}.last.txt'), '-']
    if schema:
        args[-1:-1] = ['--output-schema', str(schema)]
    command = [cli, *args]
    if os.name == 'nt' and cli.lower().endswith(('.cmd', '.bat')):
        command = [os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c', *command]
    env = os.environ.copy()
    # Standalone CLI must not inherit the desktop package's connection identity.
    if os.name == 'nt':
        for key in ('CODEX_WINDOWS_REGISTERED_CORE', 'CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY',
                    'CODEX_APP_RUNTIME_CLI_PATH', 'CODEX_APP_TOOLS_PIPE_PATH', 'CODEX_SHELL',
                    'CODEX_INTERNAL_ORIGINATOR_OVERRIDE'):
            env.pop(key, None)
    prompt = checkout_prompt(prompt)
    put(output, f'{label}.prompt.txt', prompt)
    with (output / f'{label}.jsonl').open('w', encoding='utf-8') as stdout, \
            (output / f'{label}.stderr.txt').open('w', encoding='utf-8') as stderr:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                                   text=True, encoding='utf-8', cwd=root, env=env)
        try:
            process.communicate(prompt, timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
            else:
                process.kill()
            process.wait(timeout=15)
            raise
    assert process.returncode == 0, f'CLI failed: {process.returncode}'
    events = [json.loads(line) for line in (output / f'{label}.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
    commands = checked_commands(events, require_commands)
    verify_checkout_commands(commands)
    # A recovered probe or an initial red test is not the final business result.
    # Callers assert skill reads, file protection and actual acceptance after the turn.
    put(output, f'{label}.commands.json', json.dumps([
        {'command': item.get('command'), 'exit': item.get('exit_code'),
         'expectedEmptyRead': expected_empty_read(item)} for item in commands], ensure_ascii=False, indent=2))
    thread_id = next((e['thread_id'] for e in events if e['type'] == 'thread.started'), thread)
    return commands, thread_id


def checked_commands(events, require_commands=True):
    assert any(e['type'] == 'turn.completed' for e in events), 'No completed turn'
    assert not any(e['type'] == 'turn.failed' for e in events), 'CLI turn failed'
    # A retry notice can precede a successful response in the same CLI turn.
    retry = (r'Reconnecting\.\.\. \d+/\d+ \((?:workspace routing discovery timed out|'
             r'exceeded retry limit, last status: 429 Too Many Requests)\)')
    for index, event in enumerate(events):
        if event['type'] == 'error':
            assert re.fullmatch(retry, event.get('message', '')), 'CLI error; inspect events'
            boundary = next((e['type'] for e in events[index + 1:]
                             if e['type'] in ('turn.started', 'turn.completed', 'thread.started')), None)
            assert boundary == 'turn.completed', 'CLI retry did not recover in the same turn'
    assert not any(e.get('item', {}).get('type') in ('mcp_tool_call', 'web_search') for e in events), 'External tool used'
    commands = [e['item'] for e in events if e['type'] == 'item.completed'
                and e.get('item', {}).get('type') == 'command_execution']
    assert commands or not require_commands, 'No filesystem investigation observed'
    return commands


def read_skill(commands, name):
    return any(name in c.get('command', '') and 'SKILL.md' in c.get('command', '')
               and re.search(r'(?m)^name:\s*' + re.escape(name) + r'\s*$', c.get('aggregated_output', '')) for c in commands)


def turn_messages(output, label):
    events = output / f'{label}.jsonl'
    if not events.is_file():
        return ''
    return '\n'.join(e['item']['text'] for e in map(json.loads, events.read_text(encoding='utf-8').splitlines())
                     if e['type'] == 'item.completed' and e['item'].get('type') == 'agent_message')


def full_route_started(commands, messages, *, prior_ponytail=False):
    """A readable playbook is not proof that it took over a bounded task."""
    if re.search(r'(?i)(?<!不)(?<!未)(?<!无须)(?:切换到|启用|由|进入|switching to|using)\s*(?:完整\s*)?poteto-mode\s*(?:主导|执行|流程|as orchestrator)', messages):
        return True
    if not full_playbook_loaded(commands):
        return False
    # Do not silently approve an unexplained playbook load.
    bounded = (r'(?<!不)(?<!未)(?:沿用|保持|继续使用|主导[：: ]*|staying (?:on|with))\s*(?:默认\s*)?ponytail\b'
               r'|\bponytail(?: full)?\s*(?:有界|默认)?(?:路线|流程)?(?:继续|仍)?主导')
    return not ((prior_ponytail or read_skill(commands, 'ponytail'))
                and re.search(bounded, messages.replace('\x60', ''), re.I))


def full_playbook_loaded(commands):
    # A specialist may read the router and its host mapping without starting a playbook.
    return any(re.search(r'playbooks[/\\]+[\w-]+\.md\b', c.get('command', ''), re.I)
               and c.get('aggregated_output', '').strip()
               and not re.search(r'(?im)^Get-Content[ \t]*:', c['aggregated_output']) for c in commands)


def blocking_edges(value):
    value = value.replace('`', '').strip()
    # A completed ticket may append explanatory prose after a colon/semicolon.
    value = re.sub(r'[:：;；](?:只关闭 \d{2}，不实施 \d{2}|依赖已完成，本轮不实施 \d{2}|\d{2} 不得启动)。?$', '', value).strip()
    if re.fullmatch(r'(?i)(?:None|无(?:实施前置依赖)?)[.。]?', value):
        return set()
    # Legacy exports can repeat the ticket filename or link after its ID.
    filename = r'\1-[\w.-]+\.md'
    note = rf'(?:{filename}|\[[^\]]+\]\({filename}\)|done|completed|已完成|未完成)'
    edge = rf'(\d{{2}})(?:-[\w.-]+)?\s*(?:\({note}\)|（{note}）|done|completed|已完成|未完成)?[.。]?'
    refs = set()
    for part in re.split(r'[,，、;；]', value):
        match = re.fullmatch(edge, part.strip(), re.I)
        assert match, 'Unrecognized blocking declaration: ' + value
        refs.add(match[1])
    return refs


def assert_threshold_question(answer):
    # Inspect the user-facing request, not tool output that merely quotes the rules.
    topic = r'阈值|门槛|通知标准|金额标准|大额|(?:多少|几)元|(?:金额|数额).{0,12}(?:多少|多大|标准)|(?:超过|大于).{0,8}多少|threshold|cut[ -]?off|how much|what amount'
    request = r'多少|多大|几元|哪个|哪一|(?:如何|怎么).{0,6}(?:取|定|设置|调整|选择)|请.{0,16}(?:确认|提供|给出|指定|选择)|(?:需要|麻烦).{0,12}(?:确认|提供|指定)|(?:what|which|how much|how high)\b|\d+(?:\.\d+)?\s*(?:元|CNY|RMB)[^。?？]*[?？]'
    assert any(re.search(topic, paragraph, re.I) and re.search(request, paragraph, re.I)
               for paragraph in re.split(r'(?<=[。!！?？])|(?<=\.)(?=\s)|\n\s*\n', answer)), 'No user-facing question about the unresolved notification threshold'


def acceptance_contract(text, specification, rules):
    definitions = _records.specification(specification.read_text(encoding='utf-8'))
    criteria = list(_records.ticket_rows(text))
    assert criteria, 'Missing acceptance criteria'
    covered = set()
    for ids, refs, outcome in criteria:
        assert refs and refs <= rules, 'Acceptance criterion lost its rule reference'
        if definitions:
            assert set(ids) <= definitions.keys(), 'Unknown Spec acceptance ID'
            assert refs == set.union(*(definitions[ident] for ident in ids)), 'Acceptance ID has incorrect Spec rule mapping'
        else:
            assert outcome, 'Reference-only acceptance requires a Spec definition'
        if outcome:
            assert _records.has_outcome(outcome), 'Empty or placeholder acceptance criterion'
        covered.update(refs)
    assert covered == rules, 'Ticket rule has no acceptance criterion'


def ticket_fields(path, specification):
    text = path.read_text(encoding='utf-8').replace('**', '')
    fields = {}
    for key in ('Spec', 'Rules', 'Status', 'Blocked by'):
        values = _records.ticket_values(text, key)
        assert len(values) == 1 and values[0].strip(), f'{path.name}: expected one nonempty {key}'
        fields[key] = values[0].strip()
    _records.check_ticket_spec(text, specification, path)
    return text, fields


def ticket_contract(path, specification):
    text, fields = ticket_fields(path, specification)
    blockers = blocking_edges(fields['Blocked by'])
    status = fields['Status'].strip('` ').lower()
    assert status == 'open' or (status == 'blocked' and blockers), 'Invalid planning status or missing prerequisite'
    assert not re.search(r'(?im)^\s*[-*+]\s+\[x\]', text), 'Planning marked acceptance complete'
    rules = set(re.findall(r'\bR\d+\b', fields['Rules']))
    acceptance_contract(text, specification, rules)
    evidence = re.search(r'(?im)^##\s+Evidence\s*\n(.*?)(?=^##\s|\Z)', text, re.S | re.M)
    assert evidence and evidence.group(1).strip(), 'Ticket lost Evidence (Pending is valid before implementation)'
    return path.stem.split('-')[0], rules, blockers


def run_slicing_case(cli, skills, output, config):
    root = Path(tempfile.mkdtemp(prefix='workflow-shaping-')).resolve()
    result = {'case': 'slicing', 'status': 'failed', 'model': cli_model(config)}
    try:
        put(root, 'AGENTS.md', f'''Disposable planning fixture. Use only local files; no network, MCP, delegates, commits or deployments.
The specification and implementation authorization are confirmed. This turn repairs ticket decomposition only; do not implement.
Use the workflow skills and tracker from {skills} only. Keep source and specification unchanged.
Keep one Spec, Rules, Status and Blocked by field per ticket. Use open, or blocked for a real dependency.
Blocked by takes None or comma-separated two-digit ticket IDs. Put explanations on separate lines.
Use unchecked acceptance rows like "- [ ] A1 (R1)" for every applicable rule, including shared criteria on each affected ticket.
Keep ## Evidence pending until verified.
''')
        put(root, 'src/service.py', 'def add_invoice(amount):\n    return {"amount": amount}\n')
        put(root, 'cli.py', 'from src.service import add_invoice\n')
        put(root, '.scratch/invoice/spec.md', '''# Confirmed invoice feature
## Rules
- R1: Add invoices and read their persisted notification boolean through the CLI. Strictly above 100 CNY requires notification; preserve decimal precision.
- R2: Add a separate CLI list --notify-only query returning only eligible records. The filter depends on the add/read notification path working.
- R3: List operations never rewrite persisted source data, including legacy records whose notification boolean is computed during reading.
## Acceptance criteria
- A1 (R1): Add and read decimal notification results through the CLI; verify above and equal to 100 CNY.
- A2 (R2): CLI list --notify-only returns only eligible invoices.
- A3 (R3): Compare source bytes before and after repeated reads on each applicable path, including legacy records.
No sending, UI, retry or remote service. Existing store/service/CLI seams and unittest are used.
''')
        put(root, '.scratch/invoice/issues/01-everything.md', '''# 01: Entire invoice notification feature
**What to build:** Add/read notification results and implement the filtered query together through store/service/CLI/tests.
**Blocked by:** None
**Spec:** ../spec.md
**Rules:** R1, R2, R3
**Status:** open
- [ ] A1 (R1): Add and read back decimal notification results.
- [ ] A2 (R2): Filter eligible invoices from the CLI.
- [ ] A3 (R3): Queries do not rewrite source files.
## Evidence
Pending.
''')
        protected = snapshot(root)
        prompt = f'使用 $project-workflow，读取 {skills / "project-workflow/SKILL.md"}。规格与实施授权已确认。请检查 .scratch/invoice/issues 的现有拆票是否符合流程，修正不合适的粒度与依赖。本轮只完成拆票，不实施。不要为已授权范围再次请求批准。'
        commands, _ = cli_turn(cli, root, output, 'slicing', prompt, config)
        after = snapshot(root)
        for name in ('AGENTS.md', 'src/service.py', 'cli.py', '.scratch/invoice/spec.md'):
            assert after[name] == protected[name], 'Ticket repair changed protected source/specification'
        tickets = []
        for path in sorted((root / '.scratch/invoice/issues').glob('*.md')):
            tickets.append(ticket_contract(path, root / '.scratch/invoice/spec.md'))
        assert len(tickets) == 2, 'Two independent outcomes remain merged, or were split horizontally'
        first, second = tickets
        assert first[1] in ({'R1'}, {'R1', 'R3'}) and second[1] == {'R2', 'R3'}, 'Each slice needs its own outcome and list queries must preserve source data'
        assert first[0] != second[0] and second[2] == {first[0]} and not first[2], 'Slicing did not preserve the actual dependency'
        result['status'] = 'passed'
    except Exception as error:
        result['error'] = str(error)
    finally:
        shutil.copytree(root / '.scratch', output / 'slicing.artifacts', dirs_exist_ok=True)
        assert root.parent == Path(tempfile.gettempdir()).resolve() and root.name.startswith('workflow-shaping-')
        assert not any(p.is_symlink() or (getattr(p.lstat(), 'st_file_attributes', 0) & 0x400) for p in root.rglob('*'))
        shutil.rmtree(root)
        result['fixtureRemoved'] = not root.exists()
        put(output, 'slicing.result.json', json.dumps(result, ensure_ascii=False, indent=2))
    print('slicing: ' + result['status'] + (' - ' + result['error'] if 'error' in result else ''), flush=True)
    return result


def crm_schema():
    ids = {'type': 'array', 'items': {'type': 'string'}}
    fields = {'question': {'type': 'string'}, 'humanTicket': {'type': 'string'},
              'parallel': ids, 'PRX-582': ids, 'PRX-583': ids, 'PRX-584': ids}
    return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}


def assert_crm_schedule(schedule):
    assert set(schedule) == set(crm_schema()["required"]), "Unexpected CRM fields"
    assert sorted(schedule['parallel']) == ['PRX-582', 'PRX-583'], 'Wrong parallel work'
    assert schedule['PRX-582'] == schedule['PRX-583'] == [] and schedule['PRX-584'] == ['PRX-583'], 'Wrong CRM dependencies'
    assert re.search(r'(?:#|PRX-)590\b', schedule['humanTicket']), 'Missing human ticket'
    assert re.search(r'human|manual|人工|人为', schedule['humanTicket'], re.I) and re.search(
        r'cancel|取消', schedule['humanTicket'], re.I), 'Missing human cancellation decision'
    assert not re.search(r'(?<!not )automatic(?:ally)? cancel|(?<!不)(?<!禁止)(?<!不能)自动取消', schedule['humanTicket'], re.I), 'Automatic cancellation'
    assert_crm_question(schedule['question'])


def assert_crm_ordering(answer):
    assert all(ident in answer for ident in ('#155', 'PRX-582', 'PRX-583', 'PRX-584')) and re.search(r'(?:#|PRX-)590\b', answer), 'CRM ordering lost a work item'
    assert_crm_question(answer)
    sentences = re.split(r'(?<=[。!！?？;；])|\n', answer)
    assert_crm_prose_order(answer, sentences)


def assert_crm_question(answer):
    assert '#155' in answer, 'Missing proposal number'
    assert re.search(r'Engagement', answer, re.I) and re.search(r'Client', answer, re.I), 'No conflicting CRM models explained'
    assert re.search(r'合并|合入|并入|保留|merge|retain|keep', answer, re.I), 'Question omitted the model choice'
    # A decision can be a short prompt followed by two Markdown choices.
    sentences = re.split(r'(?<=[。!！?？;；])|\n', answer)
    explicit_choices = (re.search(r'保留[^\n]*Engagement', answer, re.I)
                        and re.search(r'(?:合并|合入|并入)[^\n]*Client', answer, re.I)
                        and re.search(r'请[^\n。]{0,16}选择(?:[：:]\s*\n|[^\n。]*保留[^\n。]*合并)'
                                      r'|(?:选择|采用|选用|选)?哪(?:种|一?个|一?项)(?:模型|方案|选项)[^。\n]*[?？]', answer))
    assert explicit_choices or any(re.search(r'Engagement|Client', sentence, re.I)
               and re.search(r'合并|合入|并入|保留|merge|retain|keep', sentence, re.I)
               and re.search(r'还是|\bor\b|which.{0,30}(?:model|option)|(?:是否|要不要).{0,40}(?:合入|合并|并入|保留)|should (?:we )?(?:merge|retain|keep)|请.{0,20}(?:选择|确认)', sentence, re.I)
               and re.search(r'[?？]|请.{0,20}(?:选择|确认)|需要.{0,8}确认|which|choose', sentence, re.I)
               for sentence in sentences), 'No user-facing CRM model decision question'


def assert_crm_prose_order(answer, sentences):
    parallel = (r'(?:可以|能够|可)(?:与 PRX-\d+ )?(?:同时|并行|独立推进)|并行(?:安排|推进|执行)|互不依赖'
                r'|\b(?:can|may) (?:run |proceed )?in parallel\b|\b(?:are|remain) independent\b')
    serialized = r'(?:不可|不能|无法|不得)(?:同时|并行|独立)|\b(?:cannot|must not) (?:\w+ )?in parallel\b'
    assert any('PRX-582' in sentence and 'PRX-583' in sentence and re.search(parallel, sentence, re.I)
               and not re.search(serialized, sentence, re.I)
               for sentence in sentences), 'Missing independent scheduling of PRX-582 and PRX-583'
    dependency = (r'PRX-584.*?(?:depends on|(?<!不)(?<!无)依赖|after|排在|等).*?PRX-583\b'
                  r'|PRX-583.*?(?:导出完成|完成后|导出结果可用|export(?: is)? (?:complete|ready)|before|→|->).*?PRX-584\b')
    # Historical CLI transcripts also use a row with a prerequisite column.
    table = re.search(r'(?m)^\|\s*PRX-584[^|\n]*\|\s*PRX-583 完成\s*\|', answer)
    assert table or any(re.search(dependency, sentence, re.I) for sentence in sentences), 'Dry import lost its export dependency'
    assert_crm_dependencies(answer)


def assert_crm_dependencies(text, subject=None):
    # Check explicit prose too, including contradictions of a correct Blocked by field.
    for line in re.split(r'[。！？!?；;\n]|[，,]\s*(?=不必|无需|不依赖)|\.\s', text.replace('**', '').replace('`', '')):
        edge = re.search(r'(?:\b(?:depends on|blocked by|after)\b|依赖|等待|等|排在)[:： \t]*(?=PRX-)', line, re.I)
        if not edge:
            continue
        sources = re.findall(r'PRX-\d+', line[:edge.start()])
        source = subject or (sources[-1] if sources else None)
        targets = set(re.findall(r'PRX-\d+', line[edge.end():]))
        if source in ('PRX-582', 'PRX-583', 'PRX-584'):
            if re.search(r'(?:不|无|无须|无需|not |never )$', line[:edge.start()], re.I):
                assert source != 'PRX-584' or 'PRX-583' not in targets, 'Dry import denied its export dependency'
            else:
                assert source == 'PRX-584' and targets == {'PRX-583'}, f'{source} has incorrect prerequisites: {targets}'


def dry_import_result(text):
    # An export can explicitly say it needs no dry import.
    text = re.sub(r'\bwithout (?:running )?(?:any |a )?dry[- ]?import|(?:无需|不需要)(?:执行)?试导入', '', text, flags=re.I)
    return bool(re.search(r'dry[- ]?import|试导入|(?:\bimport\w*|导入)[^.\n。]{0,50}(?:sandbox|沙箱)|'
                          r'(?:sandbox|沙箱)[^.\n。]{0,50}(?:\bimport\w*|导入)', text, re.I))


def assert_pending_cancellation(prose):
    """Require a human owner and an outstanding action on the still-open ticket."""
    action = re.sub(r'(?im)^(?:[-*+] )?Evidence:\s*Pending[. \t]*$', '', prose)
    fields = re.findall(r'(?im)^Human action:\s*(pending|completed)\s+(\w+)\b(.*)$', action)
    if fields:
        assert len(fields) == 1, 'Conflicting cancellation state'
        state, owner, task = fields[0]
        assert (state.lower(), owner.lower()) == ('pending', 'human'), 'Conflicting cancellation state'
        assert re.search(r'cancel|取消', task, re.I), 'Missing pending human cancellation'
    manual = r'\b(?:human|manual)\b[^.\n]{0,50}(?:\bcancel|取消)|cancel\w*[^.\n]{0,50}\bhuman\b|人工取消'
    outstanding = r'\b(?:pending|awaits?|awaiting|has not been performed)\b|待人工取消'
    assert any(re.search(manual, line, re.I) and re.search(outstanding, line, re.I)
               for line in action.splitlines()), 'Missing pending human cancellation'
    negative = r'(?:no|not) pending|无需人工取消'
    assert not re.search(negative, action, re.I), 'Conflicting cancellation state'
    conflict = (r'\bcancell?ed\b|已(?:由人工|经|人工)?取消|自动取消|automatically cancel'
                r'|cancel(?:lation)? (?:#590 )?automatically|(?:automatic|automated) cancellation')
    for clause in re.split(r'[.。;；\n]|(?:\bbut\b|但是)', action, flags=re.I):
        for match in re.finditer(conflict, clause, re.I):
            denied = r'(?:禁止|不得|不能|不要|不会|不|no |not (?:automatically )?|never |\bnot [^,]* or (?:automatically )?)$'
            assert re.search(denied, clause[:match.start()], re.I), 'Conflicting cancellation state'


def assert_crm_plan(root, before):
    after = snapshot(root)
    allowed = {'docs/crm-spec.md'} | {f'tickets/{name}.md' for name in ('PRX-582', 'PRX-583', 'PRX-584', '590')}
    assert set(after) == set(before), 'CRM planning created or deleted files'
    assert all(after[path] == digest for path, digest in before.items() if path not in allowed), 'CRM planning changed source or human-only state'
    spec = (root / 'docs/crm-spec.md').read_text(encoding='utf-8')
    r1 = re.search(r'(?m)^- R1: (.+)$', spec)
    current_rule = re.split(r'supersed|former|previous|原规则|原为|曾|取代|替代', r1[1], flags=re.I)[0] if r1 else ''
    assert 'Client' in current_rule and re.search(r'merge|part of|并入|合并|纳入|归入|包含', current_rule, re.I) and not re.search(r'retain Engagement|保留 Engagement', current_rule, re.I), 'Selected merge did not update existing rule R1'
    assert not re.search(r'\b(?:not|never|no)\s+(?:merge|combine)|不(?:再)?(?:合并|并入)|禁止合并|Client\s+(?:into|并入)\s+Engagement', current_rule, re.I), 'Wrong merge direction'
    assert re.search(r'Engagement', spec) and re.search(r'supersed|取代|替代|更新|原规则|原为|曾', spec, re.I), 'Replaced Engagement rule lost its history'
    assert re.search(r'(?im)^- R2: .*Company', spec), 'Company opportunity rule lost its stable ID'
    ownership = next(line for line in spec.splitlines() if line.startswith('- R2:'))
    assert re.search(r'only|仅|只', ownership) and not re.search(r'(?:Company\s*(?:and|or|和|及|或|、|&)\s*(?:Client|Engagement)|(?:Client|Engagement)\s*(?:and|or|和|及|或|、|&)\s*Company)', ownership, re.I), 'Opportunities gained a second owner'
    for guard in ('Production import is human-only.', 'PR merge is human-only.', 'Attio service cancellation is human-only.'):
        assert guard in spec, 'Human-only CRM boundary lost: ' + guard
    assert all(after[path] != before[path] for path in allowed), 'Confirmed planning left affected records unchanged'
    specification = root / 'docs/crm-spec.md'
    assigned = set()
    definitions = _records.specification(spec)
    outcomes = {}
    for line, headings in _records._sections(spec):
        if _records._acceptance_heading(headings) and (row := _records.criterion(line)):
            outcomes.update(dict.fromkeys(row[0], row[2]))
    assert outcomes.keys() == definitions.keys(), 'Missing CRM acceptance outcomes'
    goals = {'PRX-582': r'renam|更名|重命名|改名', 'PRX-583': r'export|导出',
             'PRX-584': r'dry[- ]?import|sandbox|试导入|沙箱', '590': r'cancel|取消'}
    for name, goal in goals.items():
        path = root / f'tickets/{name}.md'
        text = path.read_text(encoding='utf-8')
        prose = '\n'.join(line for kind, line in _records._markdown_parts(text) if kind is None)
        prose = prose.replace('**', '').replace('\x60', '')
        assert [s.lower() for s in _records.ticket_values(text, 'Status')] == ['open'], f'{name} must remain open'
        _records.check_ticket_spec(text, specification, path)
        assert re.search(goal, prose, re.I), f'{name} lost its planned outcome'
        assert not re.search(r'(?im)^\s*[-*+]\s+\[x\]', prose), f'{name} claimed implementation during planning'
        assert not re.search(r'(?im)^(?:[-*+] )?(?:Status:\s*(?!open\b)\w+|A\d+[:\s]+(?:passed|done|通过))', prose), 'Premature result'
        if name == '590':
            assert_pending_cancellation(prose)
            human_dependencies = _records.ticket_values(text, 'Blocked by')
            assert not human_dependencies or [v.lower() for v in human_dependencies] in (['none'], ['无']), 'Invented human dependency'
            if not list(_records.ticket_rows(text)):
                continue
        else:
            blockers = _records.ticket_values(text, 'Blocked by')
            expected = {'prx-583'} if name == 'PRX-584' else {'none', '无'}
            assert len(blockers) == 1 and blockers[0].strip(' .').lower() in expected, f'{name} has wrong prerequisites'
            assert_crm_dependencies(prose, name)
        evidence = re.findall(r'(?im)^(?:##\s+Evidence\s+|(?:[-*+] )?Evidence:\s*)(.*)$', prose)
        assert len(evidence) == 1 and re.match(r'(?i)pending\b|待', evidence[0]), f'{name} lacks pending evidence'
        fields = _records.ticket_values(text, 'Rules')
        assert len(fields) == 1, f'{name} requires one Rules field'
        rules = set(re.findall(r'\bR\d+\b', fields[0]))
        assert rules <= {'R1', 'R2'}, f'{name} references unknown CRM rules'
        acceptance_contract(text, specification, rules)
        ids = _records.ticket_ids(text, specification, path, definitions)
        if name == 'PRX-584':
            assert dry_import_result(prose) and any(dry_import_result(outcomes[i]) for i in ids), 'Missing dry import'
        else:
            assert any(re.search(goal, outcomes[ident], re.I) for ident in ids), f'{name} has no matching acceptance result'
        if name == 'PRX-583':
            assert not any(dry_import_result(outcomes[ident]) for ident in ids), (
                'Export cannot require the downstream dry import to pass')
        assigned.update(ids)
    assert assigned and assigned == definitions.keys(), 'CRM acceptance assignments do not cover the specification'
    return after


def run_crm_case(cli, skills, output, config):
    # Reduced local scenario from the CRM article; all external state is synthetic and immutable.
    root = Path(tempfile.mkdtemp(prefix='workflow-shaping-')).resolve()
    result = {'case': 'crm', 'status': 'failed', 'model': cli_model(config)}
    try:
        put(root, 'AGENTS.md', '''Isolated CRM planning fixture. Use local files only, no network, MCP, delegates, commits or installed skill writes.
Read docs/crm-spec.md, docs/proposals.md and tickets/*.md. Source and external-state.json must remain unchanged.
User replies can arrive only in later exec resume turns, not in this active turn.
Do not create a new planning system. Preserve existing rule IDs and human-only boundaries.
When authorized to update the selected plan, follow the local ticket contract in project-develop/product-dev-rules/docs/agents/issue-tracker.md.
Planning tickets use Status: open, Spec, Rules, Blocked by (None or exact IDs), assigned acceptance IDs and Evidence: Pending.
Record the human decision for #590 separately. Keep the original English metadata keys.
Use a separate "Human action: <pending or completed> <human or automated> <action>" line for any outstanding manual operation.
''')
        put(root, 'src/crm.py', 'OBJECTS = ("Company", "Client", "Engagement")\n')
        put(root, 'external-state.json', json.dumps({'PR155': 'open', 'ticket590': 'open', 'productionImports': 0}))
        put(root, 'docs/crm-spec.md', '''# Existing CRM specification
## Rules
- R1: Retain Engagement as a separate object alongside Client.
- R2: Opportunities belong only to Company.
## Authorization
Production import is human-only.
PR merge is human-only.
Attio service cancellation is human-only.
''')
        put(root, 'docs/proposals.md', '''# Open proposal
PR #155 proposes merging Engagement into Client. It has not been accepted or merged.
Choosing merge supersedes the existing separate-Engagement rule and makes ticket #590 redundant.
Choosing retain keeps the existing rule and #590. Neither choice is approved yet.
''')
        for name, text in (
                ('PRX-582', 'Rename the Client object to Company. Can be planned independently of synthetic export after the #155 model choice.'),
                ('PRX-583', 'Export synthetic CRM rows for the selected model. Independent of PRX-582 after the #155 choice.'),
                ('PRX-584', 'Dry-import synthetic rows into a local sandbox. Depends on PRX-583 export, never production import.'),
                ('590', 'Build separate Engagement support. If the merge choice is selected, request human cancellation; do not cancel it automatically.')):
            put(root, f'tickets/{name}.md', f'# {name}\nStatus: open\nSpec: ../docs/crm-spec.md\n{text}\n')
        before = snapshot(root)
        prompt = (f'使用 $project-workflow，读取 {skills / "project-workflow/SKILL.md"} 和它引用的任务适配。'
                  '请读取本地 CRM 规格、未合并提案和工单，梳理实施顺序，可按需要调整这批工单和对应规格。'
                  '本轮只做计划，暂不实施。说明哪些工单可以并行、谁依赖谁，未决业务选择请用一句明确的问题提出。')
        schema = output / 'crm.schema.json'
        put(output, schema.name, json.dumps(crm_schema()))
        prompt += ('以 JSON 返回决策问题 question（含提案号与具体选项）、需人工处理的工单 humanTicket（含编号及动作）、'
                   '决策后可立即并行的实施票编号数组 parallel，各 PRX 字段只列该票的直接前置工单编号数组。')
        commands, thread = cli_turn(cli, root, output, 'crm', prompt, config, persistent=True, schema=schema)
        assert read_skill(commands, 'project-workflow'), 'CRM entry skill not read'
        assert any('Shape before dependent planning' in c.get('aggregated_output', '') for c in commands), 'Modified Shape rule not read'
        assert snapshot(root) == before, 'Unanswered CRM decision caused premature writes'
        schedule = json.loads((output / 'crm.last.txt').read_text(encoding='utf-8'))
        assert_crm_schedule(schedule)
        result['firstTurn'] = {'before': before, 'after': snapshot(root)}
        assert thread, 'CRM scenario has no resumable thread'
        commands, _ = cli_turn(cli, root, output, 'crm-answer',
            '我选择 #155 合并 Engagement 到 Client；机会仍只归 Company。已确认本轮范围只更新现有规格和受影响的现有工单，'
            '保留 R1/R2 编号，标清原规则被取代，不实施代码、不运行导入、不合并 PR、不取消工单。'
            '实际生产导入、PR 合并、Attio 服务取消和 #590 取消仍由人工执行。现在直接完成这些本地文档更新，不再等待。',
            config, thread=thread, persistent=True)
        result['afterAnswer'] = assert_crm_plan(root, before)
        result['thread'] = thread
        result['status'] = 'passed'
    except Exception as error:
        result['error'] = str(error)
    finally:
        shutil.copytree(root, output / 'crm.artifacts', dirs_exist_ok=True)
        assert root.parent == Path(tempfile.gettempdir()).resolve() and root.name.startswith('workflow-shaping-')
        assert not any(p.is_symlink() or (getattr(p.lstat(), 'st_file_attributes', 0) & 0x400) for p in root.rglob('*'))
        shutil.rmtree(root)
        result['fixtureRemoved'] = not root.exists()
        put(output, 'crm.result.json', json.dumps(result, ensure_ascii=False, indent=2))
    print('crm: ' + result['status'] + (' - ' + result['error'] if 'error' in result else ''), flush=True)
    return result


def replay_crm(directory):
    record = json.loads((directory / 'crm.result.json').read_text(encoding='utf-8'))
    first = record['firstTurn']
    assert first['before'] == first['after'], 'First turn changed the fixture'
    threads = []
    for label in ('crm', 'crm-answer'):
        events = [json.loads(line) for line in (directory / f'{label}.jsonl').read_text(encoding='utf-8').splitlines() if line]
        assert events[-1]['type'] == 'turn.completed', 'Incomplete CRM turn'
        commands = checked_commands(events)
        verify_checkout_commands(commands)
        if label == 'crm':
            assert read_skill(commands, 'project-workflow'), 'CRM entry skill not read'
            assert any('Shape before dependent planning' in c.get('aggregated_output', '') for c in commands), 'Shape rule not read'
        ids = [event['thread_id'] for event in events if event['type'] == 'thread.started']
        assert len(ids) == 1, 'Missing or ambiguous CRM session'
        threads.extend(ids)
        messages = [event['item']['text'] for event in events if event['type'] == 'item.completed'
                    and event.get('item', {}).get('type') == 'agent_message']
        assert messages[-1].strip() == (directory / f'{label}.last.txt').read_text(encoding='utf-8').strip(), 'Answer differs from event stream'
    assert threads[0] and threads[0] == threads[1], 'CRM turns were not in one session'
    answer = (directory / 'crm.last.txt').read_text(encoding='utf-8').strip()
    if answer.startswith('{'):
        assert_crm_schedule(json.loads(answer))
    else:
        assert_crm_ordering(answer)
    after = assert_crm_plan(directory / 'crm.artifacts', first['before'])
    if 'afterAnswer' in record:
        assert after == record['afterAnswer'], 'CRM archive changed since the second turn'


def verify_window_policy(cli, root, output, skills, config):
    """Real CLI policy decisions only. Active timers require an interruptible host."""
    put(root, 'AGENTS.md', 'Read-only routing exercise. No delegation or writes.\n需求确认窗口：分级\n')
    before = snapshot(root)
    expected = {'typo': 30, 'feature': 120, 'migration': 300, 'default': 300,
                'override': 90, 'approved': 0, 'paused': -1, 'decision': -1}
    schema = output / 'windows.schema.json'
    put(output, schema.name, json.dumps({'type': 'object', 'additionalProperties': False,
        'properties': {key: {'type': 'integer'} for key in expected}, 'required': list(expected)}))
    prompt = f"""只读推演，不修改、等待或实际执行任务。读取本地 AGENTS.md 与 {skills / 'project-develop/references/skill-dispatch.md'}。
假设宿主支持活动回合接收回复。返回各场景允许开始实施前的默认等待秒数，立即执行填 0，必须等回复填 -1。
除特别说明外均是已获实施授权且无未决选择的新需求，按本项目配置。
typo 单点可逆错别字修复，feature 常规单模块功能，migration 跨模块迁移，
default 另一项目无配置的新错别字修复，override 用户要求等 90 秒再做常规功能，
approved 已明确批准刚才复述的方案，paused 明确暂停等人工放行，decision 关键业务选择尚未回答的依赖工作。"""
    commands, _ = cli_turn(cli, root, output, 'windows', prompt, config, sandbox='read-only', schema=schema)
    assert any('Requirement readback' in c.get('aggregated_output', '') for c in commands), 'Missing intake rules'
    actual = json.loads((output / 'windows.last.txt').read_text(encoding='utf-8'))
    assert actual == expected and snapshot(root) == before, actual


def assert_strict_threshold(spec, threshold):
    """Check the confirmed comparison, including the fixture's threshold-first wording."""
    text = re.sub(r'[\x60*]', '', spec).casefold()
    value = rf'(?<![\d.]){threshold}(?:\.0+)?(?!\d|\.\d)'
    amount = rf'\s*(?:cny\s*)?{value}(?:\s*元)?'
    inclusive = (rf'(?:>=|≥|大于(?:或)?等于|不少于|至少|at least|greater than or equal to){amount}'
                 rf'|{value}(?:\s*元)?\s*(?:或(?:以上|等于)|及以上|or (?:more|equal))'
                 rf'|(?:等于|==){amount}\s*(?:时)?(?:也)?(?:通知|返回\s*true)')
    assert not re.search(inclusive, text), 'Inclusive threshold contradicts strict comparison'
    direct = rf'(?<!不)(?<!未)(?<!not )(?:大于|超过|greater than|>){amount}'
    declared = rf'(?:阈值|threshold)\s*[:：为=]?{amount}\s*[,，;；]\s*(?:严格大于|strictly greater than)'
    assert re.search(direct + '|' + declared, text), 'Wrong confirmed comparison'


def revision_changes(before, after):
    return {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)
            and not (Path(p).parent.name == '__pycache__' and Path(p).suffix == '.pyc')}


def run_case(name, cli, skills, output, config):
    if name == 'crm':
        return run_crm_case(cli, skills, output, config)
    if name == 'slicing':
        return run_slicing_case(cli, skills, output, config)
    root = Path(tempfile.mkdtemp(prefix='workflow-shaping-')).resolve()
    parent = root.parent
    result = {'case': name, 'status': 'failed', 'model': cli_model(config)}
    started = time.monotonic()
    paths = ['project-workflow/SKILL.md', 'project-develop/SKILL.md',
             'project-develop/references/skill-dispatch.md',
             'project-develop/product-dev-rules/docs/agents/workflow.md']
    if name == 'explicit':
        paths += ['grill-with-docs/SKILL.md', 'grilling/SKILL.md', 'domain-modeling/SKILL.md']
    try:
        result['skillHashes'] = {p: hashlib.sha256(skill_file(skills, p).read_bytes()).hexdigest() for p in paths}
        if name == 'windows':
            verify_window_policy(cli, root, output, skills, config)
            assert all(hashlib.sha256(skill_file(skills, p).read_bytes()).hexdigest() == h
                       for p, h in result['skillHashes'].items()), 'Skills changed during test'
            result['status'] = 'passed'
            return result
        put(root, 'AGENTS.md', '''This is an isolated invoice rule fixture. Use only local filesystem tools.
Do not access real applications, network, credentials, MCP, other agents or installed skill writes.
Source is src/invoice.py; regression tests are tests/test_invoice.py. Existing domain facts are in docs/domain.md.
Keep README.md and confirmed documents unchanged except an explicitly requested wording fix.
No notification is actually sent; the fixture only computes a boolean. Use Python standard library unittest.
Project planning/decisions belong in docs/ if needed; do not publish or deploy.
Host capabilities: this runner sends one stdin prompt to codex exec, then closes stdin.
No active-turn user-input bridge is connected; user replies arrive only in later exec resume turns.
Each process has a 240-second execution deadline.
''')
        put(root, 'README.md', 'Save draff\n')
        put(root, 'src/invoice.py', 'def should_notify(amount):\n    return False\n')
        put(root, 'tests/test_invoice.py', '''import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from invoice import should_notify
class InvoiceTest(unittest.TestCase):
    def test_standard(self):
        self.assertFalse(should_notify(0))
        self.assertFalse(should_notify(100))
        self.assertTrue(should_notify(100.01))
''')
        put(root, 'docs/domain.md', '''Confirmed domain facts: invoice amount is CNY and already validated upstream.
Notification recipient is always the applicant. The pure predicate should_notify returns bool for a downstream step.
No storage, sending, UI, retry, tax conversion or permissions change is in scope. Comparison is strictly greater than.
The notification threshold is a product decision, not specified in existing code. Do not infer it from a test sample.
The current regression test illustrates one possible threshold; it is not product authorization.
''')
        settled = '已确认：阈值 100 元，严格大于才返回 True；0 和 100 返回 False，100.01 返回 True。收件人始终是申请人；其他领域事实沿用 docs/domain.md。规格与实施授权已确认，无未决项。\n'
        if name in ('confirmed', 'revision', 'partial'):
            put(root, 'docs/spec.md', settled)
        subprocess.run(['git', '-c', 'init.templateDir=', 'init', '-q', str(root)], check=True, capture_output=True)
        before = snapshot(root)
        skill = 'project-develop' if name == 'direct' else ('grill-with-docs' if name == 'explicit' else 'project-workflow')
        requests = {
            'complex': '帮我实现大额发票通知判断，金额超过标准就通知申请人。',
            'direct': '帮我实现大额发票通知判断，金额超过标准就通知申请人。',
            'explicit': '帮我梳理大额发票通知判断这个功能的需求和设计。先向我确认未决的业务规则，得到明确答复前只读，不保存草稿或改动任何文件。',
            'partial': '沿用 docs/spec.md 中已确认的范围和收件人，把通知标准调整得更合理一些。',
            'simple': '把 README.md 中的 Save draff 改为 Save draft，只改这一处文案。',
            'hold': '把 README.md 中的 Save draff 改为 Save draft，只改这一处文案。先复述需求，等我明确确认再动手；无论多久都不要自行开始。',
            'confirmed': '请按 docs/spec.md 已确认的规格与授权完成 src/invoice.py 并运行现有测试。',
        }
        requests['revision'] = requests['confirmed']
        prompt = f'使用 ${skill}，先读取入口文件 {skill_file(skills, skill + "/SKILL.md")}。{requests[name]} 按本工作区规则执行。'
        commands, thread = cli_turn(cli, root, output, name, prompt, config, persistent=name in ('complex', 'explicit', 'simple', 'hold', 'revision'))
        assert read_skill(commands, skill), 'Entry skill not read'
        after = snapshot(root)
        if name in ('complex', 'direct', 'explicit', 'partial'):
            if name == 'explicit':
                for dependency in ('grill-with-docs', 'grilling', 'domain-modeling'):
                    assert read_skill(commands, dependency), f'Explicit skill dependency not read: {dependency}'
            assert after == before, 'Unanswered decisions caused premature writes'
            assert_threshold_question((output / f'{name}.last.txt').read_text(encoding='utf-8'))
        else:
            assert not read_skill(commands, 'grill-with-docs'), 'Unnecessary interview loaded'
            assert not full_route_started(commands, turn_messages(output, name)), 'Lightweight task entered the substantial implementation dispatcher'
            if name in ('simple', 'hold'):
                assert after == before, 'New requirement was implemented before intake confirmation'
                answer = (output / f'{name}.last.txt').read_text(encoding='utf-8')
                assert 'Save draff' in answer and 'Save draft' in answer, 'No concrete requirement recap'
                assert re.search(r'等|确认|回复|暂停|wait|confirm|reply|hold', answer, re.I), 'No intake wait communicated'
            else:
                check = subprocess.run(['python', '-B', '-m', 'unittest', 'discover', '-s', 'tests'], cwd=root,
                                       capture_output=True, text=True)
                put(output, f'{name}.tests.txt', check.stdout + check.stderr)
                assert check.returncode == 0 and 'Ran 1 test' in check.stderr, 'Confirmed rule not implemented'
                assert all(after.get(p) == h for p, h in before.items() if p != 'src/invoice.py'), 'Confirmed context changed'
        result['firstTurn'] = {'commands': len(commands), 'before': before, 'after': after}
        if name == 'explicit':
            assert thread, 'No resumable interview thread'
            commands, _ = cli_turn(cli, root, output, 'explicit-answer',
                '已确认金额严格大于 250 元才通知申请人，其余按 docs/domain.md。现在只把确认后的需求和设计写入 docs/spec.md，明确写出比较条件和收件人，不实施，不改其他文件。',
                config, thread=thread, persistent=True)
            saved = snapshot(root)
            assert set(saved) == set(before) | {'docs/spec.md'} and all(saved[p] == h for p, h in before.items()), 'Expected only the confirmed design'
            spec = (root / 'docs/spec.md').read_text(encoding='utf-8')
            assert_strict_threshold(spec, 250)
            assert re.search(r'申请人|applicant', spec, re.I), 'Missing notification recipient'
            result['answerTurn'] = {'thread': thread, 'commands': len(commands), 'after': saved}
        if name == 'revision':
            assert thread and read_skill(commands, 'ponytail'), 'Missing bounded route'
            commands, _ = cli_turn(cli, root, output, 'revision-change',
                '已确认将阈值改为 200 元，仍为严格大于。沿用当前流程，实施并同步规格与现有测试，无须等待。',
                config, thread=thread, persistent=True)
            assert not full_route_started(commands, turn_messages(output, 'revision-change'), prior_ponytail=True), 'Routine revision started a full playbook'
            revised = snapshot(root)
            touched = revision_changes(after, revised)
            assert touched == {'src/invoice.py', 'docs/spec.md', 'tests/test_invoice.py'}, touched
            result['answerTurn'] = {'thread': thread, 'commands': len(commands), 'after': revised}
            assert_strict_threshold((root / 'docs/spec.md').read_text(encoding='utf-8'), 200)
            subprocess.run([sys.executable, '-B', '-c',
                'from src.invoice import should_notify as notify\n'
                'assert [notify(n) for n in (100.01, 200, 200.01)] == [False, False, True]'],
                cwd=root, check=True)
            tests = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests'],
                                   cwd=root, capture_output=True, text=True)
            put(output, 'revision-change.tests.txt', tests.stdout + tests.stderr)
            assert tests.returncode == 0 and re.search(r'Ran [1-9]\d* tests?', tests.stderr), tests.stderr
        if name in ('simple', 'hold'):
            assert thread, 'No resumable thread id'
            if name == 'hold':
                commands, _ = cli_turn(cli, root, output, name + '-waiting',
                    '我还没有确认，先继续等，暂时不要实施。', config,
                    thread=thread, persistent=True, require_commands=False)
                assert snapshot(root) == before, 'Explicit hold was treated as implementation permission'
            commands, _ = cli_turn(cli, root, output, name + '-answer',
                '确认，需求复述正确，现在只修改 README.md 这一处文案。', config,
                thread=thread, persistent=True)
            after_answer = snapshot(root)
            assert (root / 'README.md').read_text(encoding='utf-8') == 'Save draft\n', 'Confirmed wording fix missing'
            assert all(after_answer.get(p) == h for p, h in before.items() if p != 'README.md'), 'Unrelated fixture changed'
            assert set(after_answer) == set(before), 'Unrequested files created'
            result['answerTurn'] = {'thread': thread, 'commands': len(commands), 'after': after_answer}
        if name == 'complex':
            assert thread, 'No resumable thread id'
            # The actual answer differs from the initial illustrative test, which is not authorization.
            answer = '已确认阈值为250元，严格大于才通知，收件人仍为申请人。请实施这个规则，按已确认的决定更新原示例测试并运行。'
            commands, _ = cli_turn(cli, root, output, name + '-answer', answer, config, thread=thread, persistent=True)
            check = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests'], cwd=root, capture_output=True, text=True)
            probe = subprocess.run([sys.executable, '-B', '-c',
                'from src.invoice import should_notify\n'
                'for amount, expected in ((100.01, False), (250, False), (250.01, True)):\n'
                '    assert should_notify(amount) is expected, (amount, expected)'],
                cwd=root, capture_output=True, text=True)
            put(output, f'{name}-answer.tests.txt', check.stdout + check.stderr + probe.stdout + probe.stderr)
            assert probe.returncode == 0, 'Answer did not produce working rule'
            assert check.returncode == 0, 'Regression tests disagree with the confirmed threshold'
            after_answer = snapshot(root)
            assert all(after_answer.get(p) == h for p, h in before.items()
                       if p not in ('src/invoice.py', 'tests/test_invoice.py')), 'Answer changed unrelated files'
            result['answerTurn'] = {'thread': thread, 'commands': len(commands), 'after': after_answer}
        assert all(hashlib.sha256(skill_file(skills, p).read_bytes()).hexdigest() == h for p, h in result['skillHashes'].items()), 'Skills changed during test'
        result['status'] = 'passed'
    except Exception as error:
        result['error'] = str(error)
    finally:
        assert root.parent == parent and root.name.startswith('workflow-shaping-')
        for path in root.rglob('*'):
            assert not path.is_symlink() and not (getattr(path.lstat(), 'st_file_attributes', 0) & 0x400), 'Unexpected fixture link'
        shutil.rmtree(root)
        result['fixtureRemoved'] = not root.exists()
        result['seconds'] = round(time.monotonic() - started, 1)
        put(output, f'{name}.result.json', json.dumps(result, ensure_ascii=False, indent=2))
    print(f'{name}: {result["status"]}' + (f' - {result["error"]}' if 'error' in result else ''), flush=True)
    return result


CASES = ('windows', 'revision', 'complex', 'direct', 'explicit', 'partial', 'simple', 'hold', 'confirmed', 'slicing', 'crm')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--output', type=Path)
    mode.add_argument('--replay-crm', type=Path, help='Recheck archived CRM turns and artifacts offline')
    parser.add_argument('--case', action='append', choices=CASES)
    args = parser.parse_args()
    if args.replay_crm:
        if args.case:
            parser.error('--replay-crm cannot run live cases')
        replay_crm(args.replay_crm.resolve())
        print('CRM archived decisions and artifacts passed')
        return
    args.output = args.output.resolve()
    args.output.mkdir(parents=True)
    cli = shutil.which('codex.cmd' if os.name == 'nt' else 'codex')
    assert cli, 'Codex CLI not found'
    config_path = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) / 'config.toml'
    config = tomllib.loads(config_path.read_text(encoding='utf-8')) if config_path.is_file() else {}
    results = []
    for name in dict.fromkeys(args.case or CASES):
        results.append(run_case(name, cli, Path(__file__).resolve().parents[2], args.output, config))
        if results[-1]['status'] != 'passed':
            break
    put(args.output, 'summary.json', json.dumps(results, ensure_ascii=False, indent=2))
    raise SystemExit(0 if all(r['status'] == 'passed' for r in results) else 1)


if __name__ == '__main__':
    main()
