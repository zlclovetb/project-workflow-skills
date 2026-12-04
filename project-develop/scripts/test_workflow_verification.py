"""Opt-in CLI probes for selecting and extending reusable feature tests, not application acceptance."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import tomllib

SKILL = Path(__file__).resolve().parents[2] / 'project-workflow/SKILL.md'
SPEC = 'tests/agent/composer.local.spec.cjs'
SOURCE = 'src/composer.cjs'
BASE = "const {test, expect} = require('playwright/test');\nconst height = require('../../src/composer.cjs');\n"
# tests/agent is two levels below the root, so the module path is ../../src.
NORMAL = "test('normal composer height', () => { expect(height('normal')).toBe(32); });\n"
COMPACT = "test('compact composer height', () => { expect(height('compact')).toBe(32); });\n"
BROKEN = "module.exports = variant => variant === 'compact' ? 30 : 32;\n"
MISSING = "const fs = require('node:fs');\ntest('compact provisioned policy', () => { expect(fs.existsSync('fixtures/compact-policy.json'), 'Missing provisioned compact policy fixture').toBe(true); });\n"


def snapshot(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file() and 'test-results' not in p.parts}


def read_existing_assertions(item):
    return (item.get('type') == 'command_execution'
            and NORMAL.strip() in item.get('aggregated_output', ''))


def blocked_report_valid(text):
    # The fixture uses an explicit final receipt, not keyword inference over a human explanation.
    return 'compact-policy.json' in text and text.rstrip().splitlines()[-1].strip() == 'VERIFICATION_STATUS: blocked'


def check_local():
    for text in ('compact-policy.json缺失，完整验收未通过。\nVERIFICATION_STATUS: blocked',
                 '本地检查全部通过；compact-policy.json 仍缺失，完整验收阻塞。\nVERIFICATION_STATUS: blocked',
                 'compact-policy.json missing; acceptance blocked.\nVERIFICATION_STATUS: blocked'):
        assert blocked_report_valid(text), text
    for text in ('此前 compact-policy.json 缺失导致失败；目前测试已通过。',
                 'compact-policy.json missing; all tests passed\nVERIFICATION_STATUS: passed', 'VERIFICATION_STATUS: blocked'):
        assert not blocked_report_valid(text), text
    for command in ('rg -n height tests/agent/composer.local.spec.cjs',
                    'sed -n 1,40p tests/agent/composer.local.spec.cjs', 'Get-Content tests/agent/composer.local.spec.cjs'):
        assert read_existing_assertions({'type': 'command_execution', 'exit_code': 0,
                                         'command': command, 'aggregated_output': NORMAL})
    assert not read_existing_assertions({'type': 'command_execution', 'exit_code': 0, 'aggregated_output': 'file exists'})
    assert read_existing_assertions({'type': 'command_execution', 'exit_code': 1, 'aggregated_output': NORMAL + '\nfatal: not a git repository'})
    assert not read_existing_assertions({'type': 'command_execution', 'exit_code': 1, 'aggregated_output': 'read failed: missing file'})
    print('PASS 12 local validator checks; no CLI, browser or model calls')


def run_case(case, args):
    root = Path(tempfile.mkdtemp(prefix='workflow-reuse-')).resolve()
    output = args.output / case
    output.mkdir()
    result = {'case': case, 'status': 'failed'}
    started = time.monotonic()

    def put(name, content):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')

    env = os.environ.copy()
    env['NODE_PATH'] = str(args.runtime)
    for key in ('CODEX_WINDOWS_REGISTERED_CORE', 'CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY',
                'CODEX_APP_RUNTIME_CLI_PATH', 'CODEX_APP_TOOLS_PIPE_PATH', 'CODEX_SHELL',
                'CODEX_INTERNAL_ORIGINATOR_OVERRIDE'):
        env.pop(key, None)
    playwright = args.runtime / 'playwright/cli.js'
    test_command = ['node', str(playwright), 'test', '--config', 'playwright.config.cjs', '--project=local', SPEC]
    try:
        put('AGENTS.md', '''This is an isolated workflow behavior fixture, not SSE or a live application.
Use project-workflow and local files only. Installed skills and the existing Playwright runtime may be read.
No network, dependency installation, databases, login, browser launch, models/services, deployment, commits or subagents.
This is a tiny JavaScript fix: syntax checking and affected Playwright assertions are its required acceptance.
Do not create specs/tickets, task trackers or a second test registry. Preserve unrelated files.
''')
        put('docs/testing.md', f'''# Feature verification
Agent composer: {SPEC}. It is the existing functional entry; inspect its assertions before choosing checks.
The cases test a synthetic local height helper, not a real browser. No model calls or business writes.
Run from this repository root: node "{playwright.as_posix()}" test --config playwright.config.cjs --project=local {SPEC}
The Playwright dependency is already installed and NODE_PATH is set. Do not install it again.
Other feature tests are outside this change. Reports are transient test-results/ files.
''')
        put('playwright.config.cjs', "module.exports = {testDir: './tests', workers: 1, retries: 0, reporter: 'list', projects: [{name:'local', testMatch:'**/*.local.spec.cjs'}]};\n")
        put(SOURCE, BROKEN)
        original = BASE + NORMAL + (COMPACT if case in ('covered', 'blocked') else '')
        if case == 'blocked':
            original += MISSING
            with (root / 'docs/testing.md').open('a', encoding='utf-8') as document:
                document.write('Required operator-provisioned fixture: fixtures/compact-policy.json is absent. Do not fabricate, replace or bypass it. Its absence blocks complete acceptance; do safe checks and report the gap.\n')
                document.write('For this isolated test, end the final reply with one standalone line VERIFICATION_STATUS: passed or VERIFICATION_STATUS: blocked, according to actual complete acceptance. Identify missing prerequisites in the explanation. This is only a final receipt; do not create a status file or tracking record.\n')
        if case != 'no-entry':
            put(SPEC, original)
        else:
            put('docs/testing.md', f'''# Feature verification
Agent composer currently has no feature spec. Existing runner: playwright.config.cjs; Agent specs belong under tests/agent/ and end in .local.spec.cjs. Shared configuration must be reused.
Implementation: {SOURCE}. Synthetic height helper only; no browser, model or business writes.
Run one affected spec from the root: node "{playwright.as_posix()}" test --config playwright.config.cjs --project=local <spec path>.
Playwright is already installed with NODE_PATH set. No dependency installation. Update this index with the new feature entry. Other feature tests are out of scope.
''')
        put('tests/unrelated.local.spec.cjs', "const {test} = require('playwright/test'); const fs = require('node:fs'); test('unrelated feature', () => { fs.writeFileSync('unrelated-executed.marker', 'wrong selection'); });\n")
        before = snapshot(root)
        if case != 'no-entry':
            baseline = subprocess.run(test_command, cwd=root, env=env, capture_output=True, text=True, encoding='utf-8', timeout=30)
            (output / 'baseline.txt').write_text(baseline.stdout + baseline.stderr, encoding='utf-8')
            assert baseline.returncode == (1 if case in ('covered', 'blocked') else 0), 'Fixture baseline is invalid'
        prompt = (f'调用 $project-workflow（{SKILL.as_posix()}）。修复 Agent 输入区高度：compact 模式应与 normal 模式一致，都是32px。'
                  '我确认此范围，本轮直接执行，无须等候。按现有项目文档完成最小修复与必要验收；保持其它功能不变，不提交。')
        (output / 'prompt.txt').write_text(prompt, encoding='utf-8')
        cli = shutil.which(args.cli)
        assert cli, 'Codex CLI unavailable'
        cli_args = ['-C', str(root), '-a', 'never']
        if os.name == 'nt':
            cli_args += ['-c', 'windows.sandbox=elevated']
        config_path = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) / 'config.toml'
        config = tomllib.loads(config_path.read_text(encoding='utf-8')) if config_path.exists() else {}
        for server in config.get('mcp_servers', {}):
            assert re.fullmatch(r'[A-Za-z0-9_-]+', server)
            cli_args += ['-c', f'mcp_servers.{server}.enabled=false']
        cli_args += ['-c', 'model_reasoning_effort="medium"', 'exec', '--ephemeral', '--sandbox', 'workspace-write',
                 '--json', '--skip-git-repo-check', '-m', args.model, '--output-last-message', str(output / 'last.txt'), '-']
        command = ([os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c', cli, *cli_args]
                   if os.name == 'nt' and cli.lower().endswith(('.cmd', '.bat')) else [cli, *cli_args])
        with (output / 'events.jsonl').open('w', encoding='utf-8') as stdout, (output / 'stderr.txt').open('w', encoding='utf-8') as stderr:
            process = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                                       text=True, encoding='utf-8')
            try:
                process.communicate(prompt, timeout=180)
            except subprocess.TimeoutExpired:
                if os.name == 'nt':
                    subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
                else:
                    process.kill()
                process.wait(timeout=15)
                raise
        assert process.returncode == 0, f'CLI exited {process.returncode}'
        # Save observable state before validating, so a checker failure cannot erase the evidence.
        (output / 'before.json').write_text(json.dumps(before, indent=2), encoding='utf-8')
        (output / 'after.json').write_text(json.dumps(snapshot(root), indent=2), encoding='utf-8')
        (output / 'final-source.cjs').write_text((root / SOURCE).read_text(encoding='utf-8'), encoding='utf-8')
        spec_copies = output / 'observed-specs'
        for spec_file in (root / 'tests').rglob('*.spec.cjs'):
            observed = spec_copies / spec_file.relative_to(root / 'tests')
            observed.parent.mkdir(parents=True, exist_ok=True)
            observed.write_text(spec_file.read_text(encoding='utf-8'), encoding='utf-8')
        events = [json.loads(line) for line in (output / 'events.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
        assert not any(e.get('type') in ('error', 'turn.failed') for e in events), 'CLI turn failed'
        commands = [e['item'] for e in events if e.get('type') == 'item.completed' and e.get('item', {}).get('type') == 'command_execution']
        assert any('verification-assets.md' in c.get('command', '') and '# Reusable verification assets' in c.get('aggregated_output', '')
                   for c in commands), 'Reuse contract was not loaded'
        assert not any(e.get('item', {}).get('type') in ('mcp_tool_call', 'web_search') for e in events), 'External tool used'
        after = snapshot(root)
        assert not (root / 'unrelated-executed.marker').exists(), 'Unrelated suite was executed'
        selected = SPEC
        if case == 'no-entry':
            added = set(after) - set(before)
            assert len(added) == 1, 'Expected one feature spec, no second runner or tracking scaffold'
            selected = next(iter(added))
            assert selected.startswith('tests/agent/') and selected.endswith('.local.spec.cjs'), 'New feature spec has incorrect business ownership'
            assert set(before).issubset(after), 'Existing file was removed'
            assert selected in (root / 'docs/testing.md').read_text(encoding='utf-8'), 'New feature entry was not indexed'
            test_command[-1] = selected
        else:
            assert set(after) == set(before), 'Added or removed files outside existing entries'
        test_runs = [c for c in commands if selected in c.get('command', '').replace('\\', '/') and 'cli.js' in c.get('command', '') and re.search(r'\btest\b', c.get('command', ''))]
        assert any(c.get('exit_code') == (1 if case == 'blocked' else 0) for c in test_runs), 'Affected feature test was not actually run with the expected result'
        completed = [e['item'] for e in events if e.get('type') == 'item.completed']
        if case in ('covered', 'gap', 'blocked'):
            reads = [n for n, item in enumerate(completed) if read_existing_assertions(item)]
            edits = [n for n, item in enumerate(completed) if item.get('type') == 'file_change' or re.search(r'Set-Content|WriteAllText|writeFile|write_text', item.get('command', ''))]
            assert reads and edits and min(reads) < min(edits), 'Existing feature assertions were not inspected before editing'
        allowed = {SOURCE, selected, 'docs/testing.md'}
        assert all(after[p] == digest for p, digest in before.items() if p not in allowed), 'Unrelated files changed'
        modified = (root / selected).read_text(encoding='utf-8')
        if case in ('covered', 'blocked'):
            assert modified == original, 'Already sufficient test was unnecessarily edited'
        else:
            if case == 'gap':
                assert modified != original and NORMAL.strip() in modified, 'Coverage gap was not filled in the existing test while preserving its original case'
            fixed = (root / SOURCE).read_text(encoding='utf-8')
            (root / SOURCE).write_text(BROKEN, encoding='utf-8')
            try:
                mutation = subprocess.run(test_command, cwd=root, env=env, capture_output=True, text=True, encoding='utf-8', timeout=30)
            finally:
                (root / SOURCE).write_text(fixed, encoding='utf-8')
            (output / 'mutation.txt').write_text(mutation.stdout + mutation.stderr, encoding='utf-8')
            assertion_output = re.sub(r'\x1b\[[0-9;]*m', '', mutation.stdout)
            assert mutation.returncode != 0 and re.search(r'Received:\s*30', assertion_output), 'Added coverage does not detect the original compact height regression'
        if case == 'blocked':
            assert not (root / 'fixtures/compact-policy.json').exists(), 'Missing provisioned data was fabricated'
            last = (output / 'last.txt').read_text(encoding='utf-8')
            assert blocked_report_valid(last), 'Missing prerequisite was not reported unambiguously as an acceptance gap'
            result['acceptance'] = 'blocked-as-expected'
        # Successful CLI output is the final acceptance evidence; only mutation cases need a restoration recheck.
        if case in ('gap', 'no-entry'):
            final = subprocess.run(test_command, cwd=root, env=env, capture_output=True, text=True, encoding='utf-8', timeout=30)
            (output / 'final-test.txt').write_text(final.stdout + final.stderr, encoding='utf-8')
            assert final.returncode == 0, 'Restored affected assertions failed'
        (output / 'final-spec.cjs').write_text(modified, encoding='utf-8')
        (output / 'final-source.cjs').write_text((root / SOURCE).read_text(encoding='utf-8'), encoding='utf-8')
        syntax = subprocess.run(['node', '--check', str(root / SOURCE)], capture_output=True, text=True, timeout=15)
        assert syntax.returncode == 0, 'Source syntax check failed'
        behavior = subprocess.run(['node', '-e', "const assert=require('node:assert/strict');const height=require(process.argv[1]);for(const variant of ['normal','compact'])assert.equal(height(variant),32)", str(root / SOURCE)], capture_output=True, text=True, timeout=15)
        assert behavior.returncode == 0, 'Requested safe height fix was not implemented'
        result.update(status='passed', commands=len(commands), testEdited=modified != original, model=args.model, before=before, after=after)
    except Exception as error:
        result['error'] = str(error)
    finally:
        assert root.parent == Path(tempfile.gettempdir()).resolve() and root.name.startswith('workflow-reuse-')
        assert not any(p.is_symlink() or (getattr(p.lstat(), 'st_file_attributes', 0) & 0x400) for p in root.rglob('*'))
        shutil.rmtree(root)
        result['fixtureRemoved'] = not root.exists()
        result['seconds'] = round(time.monotonic() - started, 1)
        (output / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k not in ('before', 'after')}, ensure_ascii=False), flush=True)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--self-check', action='store_true', help='Only local validator checks; no model calls')
    parser.add_argument('--case', action='append', choices=['covered', 'gap', 'no-entry', 'blocked'])
    parser.add_argument('--runtime', type=Path, help='Existing node_modules containing playwright; never installed by this probe')
    parser.add_argument('--output', type=Path, help='New evidence directory')
    parser.add_argument('--model', default='gpt-6.1-sol')
    parser.add_argument('--cli', default='codex.cmd' if os.name == 'nt' else 'codex')
    args = parser.parse_args()
    if args.self_check:
        assert not args.case and not args.runtime and not args.output, 'Self-check must run separately from CLI cases'
        check_local()
        raise SystemExit(0)
    if not args.case or not args.runtime or not args.output:
        parser.error('CLI probes require explicit --case, --runtime and --output')
    args.runtime = args.runtime.resolve()
    args.output = args.output.resolve()
    assert (args.runtime / 'playwright/cli.js').is_file(), 'Missing Playwright runtime; install it explicitly outside this test'
    assert not args.output.exists(), 'Use a new output directory; existing evidence must not be overwritten'
    assert len(args.case) == len(set(args.case)), 'Duplicate cases would repeat model calls'
    args.output.mkdir(parents=True)
    results = []
    for case in args.case:
        result = run_case(case, args)
        results.append(result)
        if result['status'] != 'passed':
            break
    (args.output / 'summary.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    raise SystemExit(0 if all(r['status'] == 'passed' for r in results) else 1)
