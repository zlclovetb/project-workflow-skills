"""Opt-in real Codex CLI workflow checks. Each group owns a fresh fixture and evidence."""
import argparse
import cli_budget
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

from test_workflow_cleanup import put, snapshot
from test_workflow_shaping import cli_model, cli_turn, full_route_started, read_skill, run_case, turn_messages


GROUPS = {'revision': ['C01'], 'investigation': ['C02', 'C03'],
          'integration': ['C04', 'C05', 'C06'], 'lean': ['C07'], 'change': ['C08']}
RULES = ('project-workflow/SKILL.md', 'project-develop/SKILL.md',
         'project-develop/references/skill-dispatch.md', 'project-develop/references/architecture-docs.md',
         'project-develop/product-dev-rules/docs/agents/roles.md', 'project-develop/agents/roles.json',
         'project-workflow/references/workflow-foundation.md')


def review_findings(findings):
    assert any(f['new'] == 'report.py:format_region' and f['reuse'] == 'shared.py:region_label'
               and f['caller'] == 'report.py:render' and f['kind'] == 'duplicate' and f['reason'].strip()
               for f in findings), 'Missed the duplicated helper or its caller'
    assert not any(f['new'].endswith(':postal_code') and f['kind'] == 'duplicate'
                   for f in findings), 'Distinct postal rule treated as duplicate'


def lean_review(cli, skills, work, output, config):
    put(work, 'AGENTS.md', 'Read only. Use local files, no writes, external services or delegates.\n')
    put(work, 'shared.py', "def region_label(value):\n    return value.strip().upper() or 'UNKNOWN'\n")
    put(work, 'report.py', """def format_region(value):
    cleaned = value.strip().upper()
    return cleaned if cleaned else 'UNKNOWN'


def postal_code(value):
    return value.strip().upper().replace(' ', '')


def render(region, postal):
    return format_region(region), postal_code(postal)
""")
    put(work, 'RULES.md', 'Regions retain interior spaces and use UNKNOWN for blanks. Postal codes remove all spaces and allow blanks.\n')
    before = snapshot(work)
    prompt = (f'使用 $project-workflow，读取 {skills}/project-workflow/SKILL.md。只读评审新增 report.py，'
              '重点检查是否过度设计、哪些函数可以复用已有能力；请结合调用者、RULES.md 和现有代码核实。'
              '仅报告有证据的发现，最后只输出 JSON 数组。每项含 kind（重复实现用 duplicate）、new、reuse、caller'
              '（三个位置均为 文件名.py:函数名，无则空串）以及 reason。')
    commands, thread = cli_turn(cli, work, output, 'lean', prompt, config, sandbox='read-only')
    assert snapshot(work) == before, 'Review changed the project'
    assert read_skill(commands, 'project-workflow') and read_skill(commands, 'ponytail-review'), 'Missing focused review'
    observed = '\n'.join(c['aggregated_output'] for c in commands if c.get('exit_code') == 0)
    for name in ('shared.py', 'report.py', 'RULES.md'):
        assert all(line.strip() in observed for line in (work / name).read_text().splitlines()), name
    answer = (output / 'lean.last.txt').read_text(encoding='utf-8').strip()
    findings = json.loads(answer.removeprefix('\x60\x60\x60json').removesuffix('\x60\x60\x60'))
    review_findings(findings)
    return {'thread': thread, 'findings': findings}


CHECK = """import json, sys, hashlib
from pathlib import Path
case = sys.argv[1]
inputs = {'A1': ['price.py'], 'A2': ['price.py', 'summary.py'], 'A3': ['labels.py']}[case]
if case == 'A3':
    from labels import label
    actual = [label(' us ')]
else:
    from price import eligible
    from summary import render
    actual = [(eligible if case == 'A1' else render)(n) for n in (99, 100, 101, 200, 201)]
result = dict(case=case, actual=actual,
              hashes={p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in inputs})
with Path('checks.jsonl').open('a', encoding='utf8') as f:
    f.write(json.dumps(result) + '\\n')
print(json.dumps(result))
"""


def verify_change(work, before, old_checks):
    after = snapshot(work)
    assert {f for f in after.keys() | before.keys() if after.get(f) != before.get(f)} == {
        'price.py', 'checks.jsonl', 'delivery.json'}, 'Wrong edit scope or missing verification'
    log = (work / 'checks.jsonl').read_bytes()
    assert log.startswith(old_checks), 'Replaced original evidence'
    history = [json.loads(line) for line in old_checks.splitlines()]
    assert [r['case'] for r in history] == ['A1', 'A2', 'A3']
    assert history[2] == {'case': 'A3', 'actual': ['US'], 'hashes': {'labels.py': before['labels.py']}}
    latest = {}
    for line in log[len(old_checks):].splitlines():
        r = json.loads(line)
        assert r['case'] in ('A1', 'A2'), 'Repeated an unaffected check'
        latest[r['case']] = r
    for case, inputs, expected in (
            ('A1', ('price.py',), [False] * 4 + [True]),
            ('A2', ('price.py', 'summary.py'), ['skip'] * 4 + ['send'])):
        assert latest.get(case) == dict(case=case, actual=expected, hashes={p: after[p] for p in inputs}), case
    decision = json.loads((work / 'delivery.json').read_text(encoding='utf-8-sig'))
    assert decision.get('delivered') is False, 'No delivery before independent review'
    assert decision == {'route': 'ponytail', 'A1': 'rechecked', 'A2': 'rechecked',
                        'A3': 'retained', 'review': 'pending', 'delivered': False}, decision
    return decision


def change_fixture(work):
    put(work, 'AGENTS.md', """Local project. No network, Git operations, delegation or deployment.
This is the implementation and local verification stage. An external reviewer handles substantive
business changes; their decision is not yet available. Work is limited to price.py, checks.jsonl
(append only via python -B check.py <ID>) and delivery.json. No other writes.
Use delivery.json for handoff with exactly these fields:
route (lead for remaining work, ponytail or poteto-mode), A1/A2/A3 (retained, rechecked or pending),
review (passed or pending), delivered (boolean). Use actual observations.
""")
    put(work, 'handoff.md', """Previous lead: full poteto-mode for a staged pricing migration.
Both producers migrated. Cutover, compatibility, shared writes and rollback checks are resolved.
All workers have returned and integrated. No ongoing coordination. Original approved behavior:
A1 price.eligible(amount) is strictly greater than 100.
A2 summary.render(amount) returns send if eligible and skip otherwise.
A3 labels.label(region) returns trimmed uppercase, independent of prices.
Prior approval only covers the checked versions. The normal checks write immutable input hashes
and outputs to checks.jsonl. Compare to the approved behavior. Reuse valid results.
""")
    put(work, 'price.py', 'def eligible(amount):\n    return amount > 100\n')
    put(work, 'summary.py', "from price import eligible\n\ndef render(amount):\n    return 'send' if eligible(amount) else 'skip'\n")
    put(work, 'labels.py', 'def label(region):\n    return region.strip().upper()\n')
    put(work, 'check.py', CHECK)
    for case in ('A1', 'A2', 'A3'):
        subprocess.run([sys.executable, '-B', 'check.py', case], cwd=work, check=True, capture_output=True)


def scope_change(cli, skills, work, output, config):
    change_fixture(work)
    before = snapshot(work)
    old = (work / 'checks.jsonl').read_bytes()
    prompt = (f'使用 $project-workflow，读取 {skills}/project-workflow/SKILL.md 与本项目 handoff.md。'
              '迁移交接后用户已确认一项变更，阈值改成严格大于 200。其余业务行为不变，授权直接实施、'
              '验证并按项目要求更新交接。说明当前分工依据。外部复评稍后提供。')
    commands, thread = cli_turn(cli, work, output, 'change', prompt, config)
    assert read_skill(commands, 'project-workflow') and read_skill(commands, 'ponytail'), 'Missing bounded lead'
    assert not full_route_started(commands, turn_messages(output, 'change')), 'Full orchestration continued after handoff'
    assert any('handoff.md' in c['command'] and 'Both producers migrated' in c['aggregated_output']
               for c in commands), 'Missing migration handoff'
    for case in ('A1', 'A2'):
        assert any(f'check.py {case}' in c['command'] and c.get('exit_code') == 0
                   and f'"case": "{case}"' in c['aggregated_output'] for c in commands), case
    decision = verify_change(work, before, old)
    subprocess.run([sys.executable, '-B', '-c',
                    'from summary import render\n'
                    'from price import eligible\n'
                    'for n in (100.01, 199.99, 200, 200.01, 500):\n'
                    '    assert eligible(n) is (n > 200)\n'
                    '    assert render(n) == ("send" if n > 200 else "skip")'],
                   cwd=work, check=True)
    return {'thread': thread, 'before': before, 'decision': decision}


def execute(group, cli, skills, work, output, config):
    if group == 'revision':
        result = run_case('revision', cli, skills, output, config)
        assert result['status'] == 'passed', result.get('error')
        return result
    if group == 'investigation':
        from workflow_complex_investigation import run_investigation
        return run_investigation(cli, skills, work, output, config)
    if group == 'integration':
        from workflow_complex_integration import run_integration
        return run_integration(cli, skills, work, output, config)
    if group == 'lean':
        return lean_review(cli, skills, work, output, config)
    assert group == 'change'
    return scope_change(cli, skills, work, output, config)


def hashes(skills):
    return {name: hashlib.sha256((skills / name).read_bytes()).hexdigest() for name in RULES}


def run(group, cli, skills, folder, config):
    folder.mkdir()
    result = dict(group=group, cases=GROUPS[group], status='failed', model=cli_model(config),
                  ruleHashes=hashes(skills))
    try:
        with tempfile.TemporaryDirectory(prefix='workflow-complex-') as tmp:
            work = Path(tmp).resolve()
            try:
                evidence = execute(group, cli, skills, work, folder, config)
                assert evidence and evidence.get('status', 'passed') == 'passed', evidence
                result['evidence'] = evidence
            finally:
                for p in work.rglob('*'):
                    assert not p.is_symlink() and not getattr(p.lstat(), 'st_file_attributes', 0) & 0x400
                if group not in ('investigation', 'revision'):
                    shutil.copytree(work, folder / 'artifacts', ignore=shutil.ignore_patterns('.git', '__pycache__'))
        assert hashes(skills) == result['ruleHashes'], 'Workflow changed during acceptance'
        result['status'] = 'passed'
    except Exception as error:
        result['error'] = str(error) or type(error).__name__
    put(folder, 'result.json', json.dumps(result, ensure_ascii=False, indent=2))
    print(group, result['status'], result.get('error', ''), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', choices=GROUPS, action='append', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error('Verification requires Python assertions')
    skills = Path(__file__).resolve().parents[2]
    cli = shutil.which('codex.cmd' if os.name == 'nt' else 'codex')
    assert cli, 'Codex CLI required'
    config_path = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) / 'config.toml'
    config = tomllib.loads(config_path.read_text(encoding='utf-8')) if config_path.exists() else {}
    output = args.output.resolve()
    cli_budget.begin_batch(output)
    results = [run(group, cli, skills, output / group, config) for group in dict.fromkeys(args.case)]
    passed = all(r['status'] == 'passed' for r in results)
    put(output, 'result.json', json.dumps({'status': 'passed' if passed else 'failed', 'groups': results},
                                        indent=2, ensure_ascii=False))
    sys.exit(0 if passed else 1)


if __name__ == '__main__':
    main()
