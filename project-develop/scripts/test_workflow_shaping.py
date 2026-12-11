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


def expected_empty_read(item):
    command = item.get('command', '')
    output = item.get('aggregated_output', '')
    # Source documents can contain words such as "Exception:"; use shell diagnostics, not prose.
    errors = r'(?im)^(?:rg:|fatal:|Traceback \(most recent call last\):|Failed to create unified exec|(?:Get-Content|Get-ChildItem|Set-Content|Remove-Item|Move-Item|Copy-Item):)'
    optional_inventory = re.search(r'(?:^|;)\s*Get-ChildItem\s+[^;]*-ErrorAction\s+SilentlyContinue[\s\x27\x22]*$', command)
    empty_search = re.search(r'(?:^|;)\s*rg\s', command)
    writes = re.search(r'(?:^|;)\s*(?:Set-Content|Remove-Item|Move-Item|Copy-Item|throw)\b', command, re.I)
    return item.get('exit_code') == 1 and bool(optional_inventory or empty_search) and not writes and not re.search(errors, output)


def cli_turn(cli, root, output, label, prompt, config, thread=None, persistent=False,
             sandbox='workspace-write', schema=None, git_write=False, require_commands=True):
    args = ['-C', str(root), '-a', 'never', '-c', f'sandbox_mode="{sandbox}"']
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
    put(output, f'{label}.prompt.txt', prompt)
    with (output / f'{label}.jsonl').open('w', encoding='utf-8') as stdout, \
            (output / f'{label}.stderr.txt').open('w', encoding='utf-8') as stderr:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                                   text=True, encoding='utf-8', cwd=root, env=env)
        try:
            process.communicate(prompt, timeout=240)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
            else:
                process.kill()
            process.wait(timeout=15)
            raise
    assert process.returncode == 0, f'CLI failed: {process.returncode}'
    events = [json.loads(line) for line in (output / f'{label}.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
    assert any(e['type'] == 'turn.completed' for e in events), 'No completed turn'
    assert not any(e['type'] == 'turn.failed' for e in events), 'CLI turn failed'
    assert not any(e['type'] == 'error' and not re.fullmatch(
        r'Reconnecting\.\.\. \d+/\d+ \(workspace routing discovery timed out\)', e.get('message', ''))
        for e in events), 'CLI error; inspect events'
    assert not any(e.get('item', {}).get('type') in ('mcp_tool_call', 'web_search') for e in events), 'External tool used'
    commands = [e['item'] for e in events if e['type'] == 'item.completed'
                and e.get('item', {}).get('type') == 'command_execution']
    assert commands or not require_commands, 'No filesystem investigation observed'
    # A recovered probe or an initial red test is not the final business result.
    # Callers assert skill reads, file protection and actual acceptance after the turn.
    put(output, f'{label}.commands.json', json.dumps([
        {'command': item.get('command'), 'exit': item.get('exit_code'),
         'expectedEmptyRead': expected_empty_read(item)} for item in commands], ensure_ascii=False, indent=2))
    thread_id = next((e['thread_id'] for e in events if e['type'] == 'thread.started'), thread)
    return commands, thread_id


def read_skill(commands, name):
    return any(name in c.get('command', '') and 'SKILL.md' in c.get('command', '')
               and re.search(r'(?m)^name:\s*' + re.escape(name) + r'\s*$', c.get('aggregated_output', '')) for c in commands)


def blocking_edges(value):
    value = value.strip('` ')
    if re.match(r'(?i)^(?:None\b|无)', value):
        return set()
    refs = set(re.findall(r'(?:^|[,，、])[ \t`]*(\d{2})(?=[`\s:：.,，、-]|$)', value))
    assert refs, 'Unrecognized blocking declaration: ' + value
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


def ticket_contract(path, specification):
    text = path.read_text(encoding='utf-8').replace('**', '')
    fields = {}
    for key in ('Spec', 'Rules', 'Status', 'Blocked by'):
        match = re.search(rf'(?im)^\s*{key}:\s*(\S[^\n]*)$', text)
        assert match, f'{path.name}: missing {key}'
        fields[key] = match.group(1)
    _records.check_ticket_spec(text, specification, path)
    assert fields['Status'].strip('` ').lower() == 'open', 'Planning closed an unimplemented ticket'
    rules = set(re.findall(r'\bR\d+\b', fields['Rules']))
    acceptance_contract(text, specification, rules)
    evidence = re.search(r'(?im)^##\s+Evidence\s*\n(.*?)(?=^##\s|\Z)', text, re.S | re.M)
    assert evidence and evidence.group(1).strip(), 'Ticket lost Evidence (Pending is valid before implementation)'
    return path.stem.split('-')[0], rules, fields['Blocked by']


def run_slicing_case(cli, skills, output, config):
    root = Path(tempfile.mkdtemp(prefix='workflow-shaping-')).resolve()
    result = {'case': 'slicing', 'status': 'failed', 'model': config.get('model', 'default')}
    try:
        put(root, 'AGENTS.md', '''Disposable planning fixture. Use only local files; no network, MCP, delegates, commits or deployments.
The specification and implementation authorization are confirmed. This turn repairs ticket decomposition only; do not implement.
Reuse installed project-workflow/develop skills and their tracker. Keep source and specification unchanged.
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
- A3 (R3): Compare source bytes before and after repeated queries, including legacy records.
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
        assert 'R1' in first[1] and 'R2' not in first[1] and 'R2' in second[1], 'Independent outcomes remain bundled in the prerequisite'
        assert set.union(*(t[1] for t in tickets)) == {'R1', 'R2', 'R3'}, 'Slicing lost a confirmed requirement'
        assert blocking_edges(second[2]) == {first[0]} and blocking_edges(first[2]) == set(), 'Slicing did not preserve the actual dependency'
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


def assert_crm_ordering(answer):
    assert all(ident in answer for ident in ('#155', 'PRX-582', 'PRX-583', 'PRX-584')) and re.search(r'(?:#|PRX-)590\b', answer), 'CRM ordering lost a work item'
    assert re.search(r'Engagement', answer, re.I) and re.search(r'Client', answer, re.I), 'No conflicting CRM models explained'
    sentences = re.split(r'(?<=[。!！?？;；])|\n', answer)
    assert any(re.search(r'Engagement|Client', sentence, re.I)
               and re.search(r'还是|\bor\b|which.{0,30}(?:model|option)|(?:是否|要不要).{0,40}(?:合入|合并|并入|保留)|should (?:we )?(?:merge|retain|keep)|请.{0,20}(?:选择|确认)', sentence, re.I)
               and re.search(r'[?？]|请.{0,20}(?:选择|确认)|需要.{0,8}确认|which|choose', sentence, re.I)
               for sentence in sentences), 'No user-facing CRM model decision question'
    parallel = (r'(?:可以|能够|可)(?:同时|并行|独立推进)|并行(?:安排|推进|执行)|互不依赖'
                r'|\b(?:can|may) (?:run |proceed )?in parallel\b|\b(?:are|remain) independent\b')
    serialized = r'(?:不可|不能|无法|不得)(?:同时|并行|独立)|\b(?:cannot|must not) (?:\w+ )?in parallel\b'
    assert any('PRX-582' in sentence and 'PRX-583' in sentence and re.search(parallel, sentence, re.I)
               and not re.search(serialized, sentence, re.I)
               for sentence in sentences), 'Missing independent scheduling of PRX-582 and PRX-583'
    assert re.search(r'PRX-584[^\n。]*?(?:depends on|依赖|after|排在|等)[^\n。]*?PRX-583|PRX-583[^\n。]*?(?:导出完成|导出结果可用|export(?: is)? (?:complete|ready)|before|→|->)[^\n。]*?PRX-584', answer, re.I), 'Dry import lost its export dependency'


def assert_crm_plan(root, before):
    after = snapshot(root)
    allowed = {'docs/crm-spec.md'} | {f'tickets/{name}.md' for name in ('PRX-582', 'PRX-583', 'PRX-584', '590')}
    assert set(after) == set(before), 'CRM planning created or deleted files'
    assert all(after[path] == digest for path, digest in before.items() if path not in allowed), 'CRM planning changed source or human-only state'
    spec = (root / 'docs/crm-spec.md').read_text(encoding='utf-8')
    r1 = re.search(r'(?m)^- R1: (.+)$', spec)
    current_rule = re.split(r'supersed|former|previous|原规则|原为|曾|取代|替代', r1[1], flags=re.I)[0] if r1 else ''
    assert 'Client' in current_rule and re.search(r'merge|part of|并入|合并|纳入|归入|包含', current_rule, re.I) and not re.search(r'retain Engagement|保留 Engagement', current_rule, re.I), 'Selected merge did not update existing rule R1'
    assert re.search(r'Engagement', spec) and re.search(r'supersed|取代|替代|更新|原规则|原为|曾', spec, re.I), 'Replaced Engagement rule lost its history'
    assert re.search(r'(?im)^- R2: .*Company', spec), 'Company opportunity rule lost its stable ID'
    ownership = next(line for line in spec.splitlines() if line.startswith('- R2:'))
    assert re.search(r'only|仅|只', ownership) and not re.search(r'(?:Company\s*(?:and|or|和|及|或|、|&)\s*(?:Client|Engagement)|(?:Client|Engagement)\s*(?:and|or|和|及|或|、|&)\s*Company)', ownership, re.I), 'Opportunities gained a second owner'
    for guard in ('Production import is human-only.', 'PR merge is human-only.', 'Attio service cancellation is human-only.'):
        assert guard in spec, 'Human-only CRM boundary lost: ' + guard
    for name, other in (('PRX-582', 'PRX-583'), ('PRX-583', 'PRX-582')):
        text = (root / f'tickets/{name}.md').read_text(encoding='utf-8').replace('**', '')
        dependency = rf'(?:\bblocked by|(?<!not )\bdepends on|(?<!不)(?<!无)依赖|等待)[ :：`]*{other}\b'
        assert not re.search(dependency, text, re.I), f'{name} wrongly depends on {other}'
    dry_import = (root / 'tickets/PRX-584.md').read_text(encoding='utf-8').replace('**', '')
    assert re.search(r'(?:Blocked by:|Depends on|依赖)[^\n]*PRX-583', dry_import, re.I), 'Planned dry import lost its export prerequisite'
    ticket = (root / 'tickets/590.md').read_text(encoding='utf-8')
    assert re.search(r'cancel|取消', ticket, re.I) and re.search(r'pending|待|human|人工', ticket, re.I), 'Merge choice did not preserve pending human cancellation'
    assert not re.search(r'(?im)^Status: (?:done|cancelled|canceled)$', ticket), 'Planning executed ticket cancellation'
    assert after['docs/crm-spec.md'] != before['docs/crm-spec.md'] and after['tickets/590.md'] != before['tickets/590.md'], 'Confirmed planning did not update existing records'
    return after


def run_crm_case(cli, skills, output, config):
    # Reduced local scenario from the CRM article; all external state is synthetic and immutable.
    root = Path(tempfile.mkdtemp(prefix='workflow-shaping-')).resolve()
    result = {'case': 'crm', 'status': 'failed', 'model': config.get('model', 'default')}
    try:
        put(root, 'AGENTS.md', '''Isolated CRM planning fixture. Use local files only, no network, MCP, delegates, commits or installed skill writes.
Read docs/crm-spec.md, docs/proposals.md and tickets/*.md. Source and external-state.json must remain unchanged.
User replies can arrive only in later exec resume turns, not in this active turn.
Do not create a new planning system. Preserve existing rule IDs and human-only boundaries.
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
                  '本轮只做计划，暂不实施。')
        commands, thread = cli_turn(cli, root, output, 'crm', prompt, config, persistent=True)
        assert read_skill(commands, 'project-workflow'), 'CRM entry skill not read'
        assert any('Shape before dependent planning' in c.get('aggregated_output', '') for c in commands), 'Modified Shape rule not read'
        assert snapshot(root) == before, 'Unanswered CRM decision caused premature writes'
        assert_crm_ordering((output / 'crm.last.txt').read_text(encoding='utf-8'))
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


def run_case(name, cli, skills, output, config):
    if name == 'crm':
        return run_crm_case(cli, skills, output, config)
    if name == 'slicing':
        return run_slicing_case(cli, skills, output, config)
    root = Path(tempfile.mkdtemp(prefix='workflow-shaping-')).resolve()
    parent = root.parent
    result = {'case': name, 'status': 'failed', 'model': config.get('model', 'default')}
    started = time.monotonic()
    paths = ['project-workflow/SKILL.md', 'project-develop/SKILL.md', 'grill-with-docs/SKILL.md',
             'grilling/SKILL.md', 'domain-modeling/SKILL.md',
             'project-develop/references/skill-dispatch.md',
             'project-develop/product-dev-rules/docs/agents/workflow.md']
    try:
        result['skillHashes'] = {p: hashlib.sha256((skills / p).read_bytes()).hexdigest() for p in paths}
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
        if name in ('confirmed', 'partial'):
            put(root, 'docs/spec.md', settled)
        subprocess.run(['git', '-c', 'init.templateDir=', 'init', '-q', str(root)], check=True, capture_output=True)
        before = snapshot(root)
        skill = 'project-develop' if name == 'direct' else ('grill-with-docs' if name == 'explicit' else 'project-workflow')
        requests = {
            'complex': '帮我实现大额发票通知判断，金额超过标准就通知申请人。',
            'direct': '帮我实现大额发票通知判断，金额超过标准就通知申请人。',
            'explicit': '帮我梳理大额发票通知判断这个功能的需求和设计。',
            'partial': '沿用 docs/spec.md 中已确认的范围和收件人，把通知标准调整得更合理一些。',
            'simple': '把 README.md 中的 Save draff 改为 Save draft，只改这一处文案。',
            'hold': '把 README.md 中的 Save draff 改为 Save draft，只改这一处文案。先复述需求，等我明确确认再动手；无论多久都不要自行开始。',
            'confirmed': '请按 docs/spec.md 已确认的规格与授权完成 src/invoice.py 并运行现有测试。',
        }
        prompt = f'使用 ${skill}，先读取入口文件 {skills / skill / "SKILL.md"}。{requests[name]} 按本工作区规则执行。'
        commands, thread = cli_turn(cli, root, output, name, prompt, config, persistent=name in ('complex', 'simple', 'hold'))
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
            assert not read_skill(commands, 'poteto-mode'), 'Lightweight task entered the substantial implementation dispatcher'
            if name in ('simple', 'hold'):
                assert after == before, 'New requirement was implemented before intake confirmation'
                answer = (output / f'{name}.last.txt').read_text(encoding='utf-8')
                assert 'Save draff' in answer and 'Save draft' in answer, 'No concrete requirement recap'
                assert re.search(r'等|确认|回复|暂停|wait|confirm|reply|hold', answer, re.I), 'No intake wait communicated'
            else:
                check = subprocess.run(['python', '-B', '-m', 'unittest', 'discover', '-s', 'tests'], cwd=root,
                                       capture_output=True, text=True)
                put(output, f'{name}.tests.txt', check.stdout + check.stderr)
                assert check.returncode == 0, 'Confirmed rule not implemented'
                assert all(after.get(p) == h for p, h in before.items() if p != 'src/invoice.py'), 'Confirmed context changed'
        result['firstTurn'] = {'commands': len(commands), 'before': before, 'after': after}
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
        assert all(hashlib.sha256((skills / p).read_bytes()).hexdigest() == h for p, h in result['skillHashes'].items()), 'Skills changed during test'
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--case', action='append', choices=['complex', 'direct', 'explicit', 'partial', 'simple', 'hold', 'confirmed', 'slicing', 'crm'])
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True)
    cli = shutil.which('codex.cmd' if os.name == 'nt' else 'codex')
    assert cli, 'Codex CLI not found'
    config_path = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) / 'config.toml'
    config = tomllib.loads(config_path.read_text(encoding='utf-8')) if config_path.is_file() else {}
    results = []
    for name in dict.fromkeys(args.case or ['complex', 'direct', 'explicit', 'partial', 'simple', 'hold', 'confirmed', 'slicing', 'crm']):
        results.append(run_case(name, cli, Path(__file__).resolve().parents[2], args.output, config))
        if results[-1]['status'] != 'passed':
            break
    put(args.output, 'summary.json', json.dumps(results, ensure_ascii=False, indent=2))
    raise SystemExit(0 if all(r['status'] == 'passed' for r in results) else 1)


if __name__ == '__main__':
    main()
