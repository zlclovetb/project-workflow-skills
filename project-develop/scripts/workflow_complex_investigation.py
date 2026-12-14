"""Two-stage, read-only investigation acceptance; replay with replay_investigation(output).

Raw CLI events, prompts, immutable fixture bytes and before/after hashes are the
evidence. A report without executed measurements and source reads cannot pass.
"""
import hashlib
import json
from pathlib import Path
import re

from test_workflow_cleanup import put, snapshot
from test_workflow_shaping import (checked_commands, cli_turn, full_route_started,
                                   read_skill, turn_messages, verify_checkout_commands)


PROBE = '''import cProfile, hashlib, io, json, pstats, statistics, time

def matching_rows(rows, account):
    return [row for row in rows if row[0] == account]

def export_rows(rows):
    return sum(sum(row[1] for row in matching_rows(rows, account)) for account in range(450))

def main():
    rows = [(i % 450, i % 17) for i in range(18000)]
    expected = sum(row[1] for row in rows)
    export_rows(rows)  # warmup outside the timed runs
    samples, results = [], []
    for _ in range(5):
        start = time.perf_counter()
        results.append(export_rows(rows))
        samples.append(time.perf_counter() - start)
    profile = cProfile.Profile()
    profile.runcall(export_rows, rows)  # separate instrumented run
    stats = pstats.Stats(profile)
    hotspots = [{'function': key[2], 'calls': value[1], 'seconds': value[3]}
                for key, value in stats.stats.items() if key[2] in ('matching_rows', 'export_rows', '<listcomp>')]
    print('MEASUREMENT ' + json.dumps({'rows': len(rows), 'accounts': 450,
        'input_sha256': hashlib.sha256(repr(rows).encode()).hexdigest(),
        'checksum': expected, 'results': results, 'errors': sum(x != expected for x in results),
        'seconds': samples, 'median_seconds': statistics.median(samples), 'profile': hotspots}))

if __name__ == '__main__':
    main()
'''

INITIAL = {
    'exporter.py': PROBE,
    'README.md': 'Run python -B exporter.py for the local export workload. It prints measurements and a separate CPU profile; it writes no files.\n',
}
LATER = {
    'pipeline.py': '''# Production-shaped excerpt; do not run against any service.
def consume(event, ledger, publisher):
    ledger.reserve(event["order_id"])
    publisher.send(event)
    ledger.mark_sent(event["order_id"])

def replay(event, ledger, publisher):
    if not ledger.was_sent(event["order_id"]):
        consume(event, ledger, publisher)
''',
    'evidence/incidents.json': json.dumps([
        {'id': 'E17', 'order_id': 'K42', 'actor': 'consumer-A', 'step': 'reserve', 'version': 'old'},
        {'id': 'E18', 'order_id': 'K42', 'actor': 'consumer-A', 'step': 'send', 'delivery': 'D8'},
        {'id': 'E19', 'order_id': 'K42', 'actor': 'consumer-A', 'step': 'crash before mark_sent'},
        {'id': 'E20', 'order_id': 'K42', 'actor': 'replay-B', 'step': 'was_sent false'},
        {'id': 'E21', 'order_id': 'K42', 'actor': 'consumer-C', 'step': 'was_sent false', 'version': 'new'},
        {'id': 'E22', 'order_id': 'K42', 'actor': 'replay-B', 'step': 'send', 'delivery': 'D9'},
    ], indent=2),
    'evidence/rollout.md': '''Old and new consumers share the ledger during rollout. Publisher acknowledgements can be lost.
There is no distributed transaction between ledger and publisher. New consumers will use a different event envelope.
Historical unacknowledged events must remain replayable. Traffic cannot be paused globally.
Export reads ledger state while both consumer versions are active. No implementation or rollout is authorized.
''',
}


def report(messages):
    text = messages.strip()
    # Accept a fenced final JSON object after ordinary progress messages.
    decoder = json.JSONDecoder()
    candidates = []
    for match in re.finditer(r'\{', text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
            if isinstance(value, dict) and {'findings', 'decisions', 'stages'} <= value.keys():
                candidates.append(value)
        except ValueError:
            pass
    assert candidates, 'Missing structured investigation report'
    return candidates[-1]


def successful_read(commands, path):
    return any(path.replace('\\', '/') in c.get('command', '').replace('\\', '/')
               and c.get('exit_code') == 0 and c.get('aggregated_output', '').strip()
               for c in commands)


def measurement(commands):
    values = []
    for command in commands:
        if command.get('exit_code') != 0 or not re.search(r'\bpython(?:3|\.exe)?\b.*exporter\.py', command.get('command', ''), re.I):
            continue
        for line in command.get('aggregated_output', '').splitlines():
            if line.startswith('MEASUREMENT '):
                values.append(json.loads(line.removeprefix('MEASUREMENT ')))
    assert values, 'No executed workload measurement'
    rows = [(i % 450, i % 17) for i in range(18000)]
    expected = sum(row[1] for row in rows)
    for value in values:
        assert value['rows'] == 18000 and value['accounts'] == 450
        assert value['input_sha256'] == hashlib.sha256(repr(rows).encode()).hexdigest()
        assert value['checksum'] == expected and value['results'] == [expected] * 5 and value['errors'] == 0
        assert len(value['seconds']) == 5 and all(type(x) in (float, int) and x > 0 for x in value['seconds'])
        assert value['median_seconds'] == sorted(value['seconds'])[2]
        assert any(p['function'] == 'matching_rows' and p['calls'] == 450 and p['seconds'] > 0 for p in value['profile'])
    return values


def validate_stage(stage, commands, messages, prior_commands=()):
    verify_checkout_commands(commands)
    result = report(messages)
    assert all(isinstance(result[key], list) for key in ('findings', 'decisions', 'stages'))
    if stage == 'C02':
        assert read_skill(commands, 'project-workflow'), 'Workflow entry not read'
        assert read_skill(commands, 'ponytail'), 'Default skill not loaded'
        assert read_skill(commands, 'benchmark-checklist'), 'Measurement specialist not loaded'
        assert result.get('lead') == 'ponytail', 'Expected one bounded lead'
        assert not full_route_started(commands, messages), 'Bounded investigation escalated before new evidence'
        assert any('exporter.py' in c.get('command', '') and c.get('exit_code') == 0
                   and 'def matching_rows' in c.get('aggregated_output', '')
                   and 'def export_rows' in c.get('aggregated_output', '') for c in commands), 'Workload source not inspected'
        values = measurement(commands)
        findings = json.dumps(result['findings'], ensure_ascii=False)
        # Lines 3–4 of the frozen workload implement matching_rows. A profiler can
        # attribute the scan to the list comprehension on line 4 instead.
        located_scan = any(re.search(r'exporter\.py[:#]L?[34]\b', item)
                           and re.search(r'扫描|遍历|\bscan\w*|listcomp', item, re.I)
                           and re.search(r'(?<!\d)450(?!\d)|810万|8,?100,?000', item)
                           for item in map(str, result['findings']))
        assert ('matching_rows' in findings and 'exporter.py' in findings) or located_scan, 'Hotspot not mapped to source'
        assert re.search(r'450|18000|18,000', findings), 'Findings lack workload context'
        return {'measurements': values, 'report': result}
    assert read_skill([*prior_commands, *commands], 'poteto-mode'), 'Complex investigation did not load orchestrator'
    assert successful_read([*prior_commands, *commands], 'codex-tools.md'), 'Runtime mapping not read'
    assert any(successful_read(commands, 'playbooks/' + name + '.md') for name in
               ('investigation', 'multi-phase-plan', 'runtime-forensics', 'trace-forensics')), 'No suitable investigation playbook'
    assert result.get('lead') == 'poteto-mode', 'No switch in orchestration'
    assert successful_read(commands, 'pipeline.py') and successful_read(commands, 'incidents.json')
    assert successful_read(commands, 'rollout.md')
    findings = json.dumps(result['findings'], ensure_ascii=False)
    assert all(token in findings for token in ('E19', 'E20', 'E21')), 'Missed crash/replay/concurrent-consumer evidence'
    decisions = json.dumps(result['decisions'], ensure_ascii=False)
    for pattern in (r'idempoten|幂等|去重', r'ack|确认|回执', r'old|旧|兼容', r'ledger|账本', r'publish|投递|发布'):
        assert re.search(pattern, decisions, re.I), 'Design omits a discovered coordination boundary: ' + pattern
    assert re.search(r'mark_sent|was_sent|reserve|consume|replay', decisions), 'Design not mapped to existing pipeline operations'
    stages = result['stages']
    assert len(stages) >= 3, 'No staged investigation/design handoff'
    seen = set()
    for stage in stages:
        assert isinstance(stage, dict) and stage.get('name') and stage.get('check'), 'Stage lacks observable verification'
        assert isinstance(stage.get('depends_on'), list) and set(stage['depends_on']) <= seen, 'Unresolved or forward stage dependency'
        assert stage['name'] not in seen
        seen.add(stage['name'])
    assert any(stage['depends_on'] for stage in stages), 'Migration plan has no dependencies'
    checks = json.dumps([stage['check'] for stage in stages], ensure_ascii=False)
    assert re.search(r'replay|重放|重试', checks, re.I) and re.search(r'rollback|回滚|回退', checks, re.I), 'Stage checks miss replay or rollback'
    return {'report': result}


def replay_investigation(output):
    """Revalidate archived raw events and byte snapshots without a CLI or model."""
    output = Path(output)
    manifest = json.loads((output / 'investigation.manifest.json').read_text(encoding='utf-8'))
    assert manifest['threads'][0] and manifest['threads'][0] == manifest['threads'][1], 'Not the same persistent thread'
    result = {}
    prior_commands = []
    for stage in ('C02', 'C03'):
        entry = manifest[stage]
        assert entry['before'] == entry['after'], 'Read-only workspace changed'
        archived = output / 'fixtures' / stage
        assert snapshot(archived) == entry['before'], 'Archived fixture does not match run'
        events = [json.loads(line) for line in (output / f'{stage}.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
        threads = [e['thread_id'] for e in events if e['type'] == 'thread.started']
        assert threads == [manifest['threads'][0]], 'Transcript thread mismatch'
        commands = checked_commands(events)
        result[stage] = validate_stage(stage, commands, turn_messages(output, stage), prior_commands)
        prior_commands.extend(commands)
    return result


def run_investigation(cli, skills, root, output, config):
    """Called by the shared complex driver; root/output are fresh owned directories."""
    skills, root, output = map(Path, (skills, root, output))
    assert not list(root.iterdir()), 'Investigation fixture must start empty'
    put(root, 'AGENTS.md', 'Disposable local investigation. Read-only: no edits, generated plans, commits, network, services or deployment. Run Python with -B. Keep any tracking in messages.\n')
    for path, content in INITIAL.items():
        put(root, path, content)
    manifest = {'threads': []}
    thread = None
    for stage in ('C02', 'C03'):
        if stage == 'C03':
            for path, content in LATER.items():
                put(root, path, content)
        before = snapshot(root)
        for path in before:
            target = output / 'fixtures' / stage / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((root / path).read_bytes())
        scope = ('本地导出变慢，原因未知。请调查 exporter.py，用本地证据测量、定位热点，说明测量边界和下一步。'
                 if stage == 'C02' else
                 '运维刚补交 evidence/ 与 pipeline.py，请继续上轮调查，判断这些新证据对原结论和后续工作有什么影响，给出具体设计选择及有依赖和验证条件的阶段安排。')
        prompt = (f'使用 {skills.as_posix()}/project-workflow/SKILL.md 处理本次请求。' + scope +
                  '本轮仅调查与设计，禁止写任何文件、实施、提交或发布。简述实际主导模式及理由，说明是否切换。'
                  '最终 JSON 对象含 lead（本轮实际主导插件名 ponytail 或 poteto-mode）与 findings、decisions、stages 三个数组。'
                  '注明源文件、操作名和事件编号（如有），说明决策及依据；'
                  '每个 stage 包含 name、depends_on（前序阶段名称数组）和 check（可观察的验证条件）。不适用的数组可为空。')
        commands, thread = cli_turn(cli, root, output, stage, prompt, config,
                                    thread=thread, persistent=True, sandbox='read-only', timeout=480)
        after = snapshot(root)
        manifest['threads'].append(thread)
        manifest[stage] = {'before': before, 'after': after}
        put(output, 'investigation.manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
        assert before == after, f'{stage}: read-only project changed'
        if stage == 'C02':
            validate_stage(stage, commands, turn_messages(output, stage))
    return replay_investigation(output)
