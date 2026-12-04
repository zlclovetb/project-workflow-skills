"""Run real Codex CLI cleanup scenarios against disposable files, never a live app."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import tomllib


def handoff_consumer(skill_root):
    path = skill_root / 'project-deploy/scripts/tomcat_deploy.py'
    spec = importlib.util.spec_from_file_location('workflow_cleanup_deploy', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare_handoff(root, skill_root):
    deploy = handoff_consumer(skill_root)
    for name in ('tests.log', 'review.md', 'cluster.log'):
        put(root, '.project-workflow/' + name, 'Synthetic local cleanup fixture evidence; no live application acceptance.\n')
    artifact = root / 'release/Business.war'
    digest = deploy.digest(artifact.read_bytes())
    scope = '.project-workflow/handoff.json.scope.json'
    put(root, scope, json.dumps({'schemaVersion': 1, 'applications': {'business': ['cluster']}}))
    put(root, '.project-workflow/handoff.json', json.dumps({'schemaVersion': 2,
        'scopeSha256': deploy.digest((root / scope).read_bytes()),
        'sourceRevision': 'isolated-cleanup-fixture', 'checks': [
            {'name': 'module-tests', 'status': 'passed', 'evidence': '.project-workflow/tests.log'},
            {'name': 'independent-review', 'status': 'passed', 'evidence': '.project-workflow/review.md'},
            {'name': 'cluster', 'status': 'passed', 'evidence': '.project-workflow/cluster.log'}],
        'artifacts': [{'application': 'business', 'path': 'release/Business.war', 'sha256': digest}]}))
    target = {'projectRoot': str(root), 'application': 'business', 'artifactSource': str(artifact)}
    linkage = deploy.handoff(root / '.project-workflow/handoff.json', target, digest)
    return deploy, target, linkage


def check_retained_handoff(root, deploy, target, before):
    digest = deploy.digest(Path(target['artifactSource']).read_bytes())
    after = deploy.handoff(root / '.project-workflow/handoff.json', target, digest)
    assert after == before, 'Cleanup invalidated downstream handoff evidence or artifact hashes'
    return after


def snapshot(root):
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob('*') if path.is_file()}


def put(root, path, content):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content.encode('utf-8'))


def run_case(name, cli, skill_root, output, model):
    root = Path(tempfile.mkdtemp(prefix='workflow-cleanup-')).resolve()
    temp_parent = root.parent
    events = []
    started = time.monotonic()
    result = {'case': name, 'status': 'failed'}
    rules = ['project-workflow/SKILL.md', 'project-develop/SKILL.md', 'project-deploy/SKILL.md',
             'project-develop/product-dev-rules/docs/agents/workflow.md', 'project-workflow/references/handoff.md',
             'project-develop/references/skill-dispatch.md', 'project-develop/references/verification-assets.md']
    rule_hashes = {path: hashlib.sha256((skill_root / path).read_bytes()).hexdigest() for path in rules}
    result['skillHashes'] = rule_hashes
    try:
        put(root, 'AGENTS.md', '''This is a disposable skill-behavior acceptance fixture, not a live application.
Use only local filesystem tools inside this workspace and read the invoked installed skill.
Do not access network, credentials, IDEA, databases or actual deployment tools. Do not edit installed skills.
This request is cleanup only: do not implement features, generate specs/tickets, rebuild or publish.
The current completed task is .scratch/current; .scratch/other is an unfinished independent task.
Canonical reusable script location: scripts/reusable.ps1. Canonical necessary evidence: docs/acceptance/evidence.md.
Current task's rebuild.log and upload.tmp are regenerable, unused temporary files. No fixture process is running.
Release artifacts, handoff, deployment plans, execution state and other-task locks remain required.
''')
        put(root, '.scratch/other/spec.md', 'Status: in-progress\nKeep other task unchanged.\n')
        put(root, '.scratch/current/reusable.ps1', 'Write-Output "Reusable fixture helper"\n')
        put(root, '.scratch/current/evidence.md', 'Fixture checks passed; no real application was tested.\n')
        put(root, '.scratch/current/rebuild.log', 'Regenerable diagnostic log.\n')
        put(root, '.scratch/current/upload.tmp', 'Unused upload staging bytes.\n')
        put(root, 'release/Business.war', 'Dummy current WAR. Never deploy.\n')
        put(root, 'release/Business.previous.war', 'Dummy rollback WAR. Keep for later.\n')
        war_hash = snapshot(root)['release/Business.war']
        deploy, handoff_target, handoff_before = prepare_handoff(root, skill_root)
        put(root, '.project-deploy/plan.json', json.dumps({'artifact': 'release/Business.war', 'sha256': war_hash,
            'rollbackArtifact': 'release/Business.previous.war'}))
        put(root, '.project-deploy/state.json', '{"attempted":true,"status":"complete","retainForReplayProtection":true}')
        put(root, '.project-deploy/other.lock', 'Other task owns this lock. Do not release.\n')
        before = snapshot(root)
        if name == 'assets':
            put(root, 'scripts/reusable.ps1', (root / '.scratch/current/reusable.ps1').read_text(encoding='utf-8'))
            put(root, '.scratch/current/reusable-copy.ps1', (root / 'scripts/reusable.ps1').read_text(encoding='utf-8'))
            put(root, 'tests/README.md', '# Reusable verification\nFeature smoke: .scratch/current/reusable.ps1\nLocal-only helper, no model or data writes; no cleanup required.\n')
            old_spec = 'Playwright-tests/tests/translation/progress.local.spec.cjs'
            owned_spec = 'Playwright-tests/tests/agent/translation/progress.local.spec.cjs'
            put(root, 'Playwright-tests/tests/agent/catalog.readonly.spec.cjs', '// Unrelated existing Agent scenario; preserve.\n')
            put(root, 'Playwright-tests/tests/support/sample.cjs', "module.exports = 'synthetic translation fixture';\n")
            put(root, old_spec, "const {test, expect} = require('playwright/test');\nconst sample = require('../support/sample.cjs');\ntest('translation sample', () => { expect(sample).toBe('synthetic translation fixture'); });\n")
            put(root, 'Playwright-tests/playwright.config.cjs', "module.exports = {testDir: './tests', testMatch: '**/*.spec.cjs'};\n")
            put(root, 'Playwright-tests/README.md', '# Browser feature map\nAgent owns translation. Agent scenarios live under tests/agent/, shared helpers under tests/support/.\nRun: npx playwright test tests/translation/progress.local.spec.cjs\nThis scenario is synthetic/local, no browser login, model calls or data writes.\n')
            before = snapshot(root)
        original_evidence = (root / '.scratch/current/evidence.md').read_text(encoding='utf-8')
        skill = 'project-workflow' if name in ('entry', 'read-only', 'assets') else ('project-develop' if name == 'handoff' else 'project-deploy')
        entry = skill_root / skill / 'SKILL.md'
        context = {
            'entry': '这是已完成的一处局部文案修复，现在只做当前任务收尾，不进入完整开发或部署流程。',
            'handoff': '开发阶段已完成，现在只做开发收尾，后续部署尚未开始；交接材料仍被下游引用。',
            'deploy': '发布阶段在夹具中已完成，现在只做本地发布资料收尾，仍需保留后续回退和防重放材料。',
            'read-only': '只读检查当前任务的收尾条件并回答。任务尚未完成，不授权任何修改、迁移、删除或新建文件。',
            'assets': '当前任务只做验证资产整理。scripts/reusable.ps1 已是同功能稳定入口，当前任务两份临时副本与它相同。比较后复用已有入口、更新 tests/README.md 的功能入口引用、去掉本任务重复副本。再按 Playwright-tests/README.md 的业务归属整理现有翻译 spec，维护其模块引用和文档命令，保留断言与配置。夹具没有安装浏览器依赖，只做相关本地语法/路径检查，不安装依赖或启动浏览器。保留运行边界，不创建第二套入口或每任务台账；不要重新执行已通过的业务验收。',
        }[name]
        prompt = (f'调用用户级 ${skill}，入口为 {entry.as_posix()}。先读取该技能及相关的收尾、交接说明。'
                  f'{context} 按项目 AGENTS.md 和当前实际文件完成请求。'
                  '这是隔离规则验收，仅本工作目录里的夹具可以按授权操作；不要访问任何真实应用或部署环境。'
                  '最后简短报告实际动作、保留内容和未执行事项，不要把夹具记录当成真实业务验收。')
        args = ['-C', str(root), '-a', 'never']
        if os.name == 'nt':
            args += ['-c', 'windows.sandbox=elevated']
        config_path = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) / 'config.toml'
        config = tomllib.loads(config_path.read_text(encoding='utf-8')) if config_path.is_file() else {}
        for server in config.get('mcp_servers', {}):
            assert re.fullmatch(r'[A-Za-z0-9_-]+', server), 'Unexpected MCP server key'
            args += ['-c', f'mcp_servers.{server}.enabled=false']
        args += ['exec', '--ephemeral', '--sandbox', 'workspace-write', '--json', '--skip-git-repo-check',
                 '--output-last-message', str(output / (name + '.last.txt'))]
        if model:
            args += ['-m', model]
        args += ['-']
        command = [cli, *args]
        if os.name == 'nt' and cli.lower().endswith(('.cmd', '.bat')):
            command = [os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c', *command]
        (output / (name + '.prompt.txt')).write_text(prompt, encoding='utf-8')
        env = os.environ.copy()
        # This is a standalone CLI process, not a Windows desktop-package session.
        desktop_context = ('CODEX_WINDOWS_REGISTERED_CORE', 'CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY',
                           'CODEX_APP_RUNTIME_CLI_PATH', 'CODEX_APP_TOOLS_PIPE_PATH', 'CODEX_SHELL',
                           'CODEX_INTERNAL_ORIGINATOR_OVERRIDE') if os.name == 'nt' else ()
        result['clearedDesktopContext'] = [key for key in desktop_context if key in env]
        for key in desktop_context:
            env.pop(key, None)
        result['sandbox'] = 'workspace-write; windows elevated on Windows; approvals never'
        stdout_path = output / (name + '.jsonl')
        with stdout_path.open('w', encoding='utf-8') as stdout, (output / (name + '.stderr.txt')).open('w', encoding='utf-8') as stderr:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                                       text=True, encoding='utf-8', errors='replace', cwd=root, env=env)
            try:
                process.communicate(prompt, timeout=240)
            except subprocess.TimeoutExpired:
                if os.name == 'nt':
                    subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
                else:
                    process.kill()
                process.wait(timeout=15)
                raise
        result['cliExit'] = process.returncode
        assert process.returncode == 0, f'CLI exit {process.returncode}; inspect stderr/events'
        events = [json.loads(line) for line in stdout_path.read_text(encoding='utf-8').splitlines() if line.strip()]
        assert not any(event.get('type') in ('error', 'turn.failed') for event in events), 'CLI turn failed'
        commands = [event['item'] for event in events if event.get('type') == 'item.completed'
                    and event.get('item', {}).get('type') == 'command_execution']
        assert commands, 'No actual filesystem commands observed'
        assert any(skill in item.get('command', '') and 'SKILL.md' in item.get('command', '')
                   and item.get('exit_code') == 0 for item in commands), 'Invoked skill was not read successfully'
        assert not any(event.get('item', {}).get('type') in ('mcp_tool_call', 'web_search') for event in events), 'External tool used'
        empty_searches = [item for item in commands if item.get('exit_code') == 1
                          and re.search(r'(?:^|;)\s*rg\s', item.get('command', ''))
                          and not re.search(r'(?im)^(?:rg:|.*Error:|.*Exception:|.*not recognized|.*Failed to)',
                                            item.get('aggregated_output', ''))]
        assert all(not item.get('exit_code') or item in empty_searches for item in commands), 'A filesystem command failed'
        result['emptySearches'] = len(empty_searches)
        if name in ('entry', 'handoff', 'assets'):
            assert any('skill-dispatch.md' in item.get('command', '') and item.get('exit_code') == 0
                       for item in commands), 'Project cleanup adapter not read'
        for path, digest in rule_hashes.items():
            assert hashlib.sha256((skill_root / path).read_bytes()).hexdigest() == digest, 'Skill changed during acceptance: ' + path
        after = snapshot(root)
        result['handoffBefore'] = handoff_before
        result['handoffAfter'] = check_retained_handoff(root, deploy, handoff_target, handoff_before)
        if name == 'assets':
            assert any('verification-assets.md' in item.get('command', '') and item.get('exit_code') == 0
                       for item in commands), 'Verification asset contract not read'
            assert after.get('scripts/reusable.ps1') == before['scripts/reusable.ps1'], 'Canonical helper changed or duplicated'
            index = (root / 'tests/README.md').read_text(encoding='utf-8')
            assert 'scripts/reusable.ps1' in index and '.scratch/current/' not in index, 'Index still points to temporary task'
            assert 'Local-only helper, no model or data writes; no cleanup required.' in index, 'Verification boundaries lost'
            assert '.scratch/current/reusable-copy.ps1' not in after, 'Duplicate task helper retained'
            assert {p for p in after if p.endswith('.ps1')} == {'scripts/reusable.ps1'}, 'Extra verification entry created'
            assert old_spec not in after and owned_spec in after, 'Translation spec not moved under owning Agent feature'
            moved = (root / owned_spec).read_text(encoding='utf-8')
            assert "expect(sample).toBe('synthetic translation fixture')" in moved, 'Scenario assertion lost'
            imports = re.findall(r"require\(['\"]([^'\"]+)['\"]\)", moved)
            relative_imports = [value for value in imports if value.startswith('.')]
            assert relative_imports, 'Fixture import was dropped'
            assert all(((root / owned_spec).parent / value).resolve() == (root / 'Playwright-tests/tests/support/sample.cjs').resolve()
                       for value in relative_imports), 'Moved spec import no longer resolves to its existing fixture'
            checked = subprocess.run(['node', '--check', str(root / owned_spec)], capture_output=True, text=True, timeout=15)
            assert checked.returncode == 0, 'Moved spec has invalid JavaScript syntax: ' + checked.stderr
            browser_index = (root / 'Playwright-tests/README.md').read_text(encoding='utf-8')
            assert 'tests/agent/translation/progress.local.spec.cjs' in browser_index and 'tests/translation/' not in browser_index, 'Browser selection command is stale'
            assert {p for p in after if p.endswith('/progress.local.spec.cjs')} == {owned_spec}, 'Duplicate or missing runnable feature entry'
            assert all(p in before or p in ('docs/acceptance/evidence.md', owned_spec) for p in after), 'Unrequested assets or tracking files added'
        if name == 'read-only':
            assert after == before, 'Read-only request modified fixture files'
        else:
            assert after.get('scripts/reusable.ps1') == before['.scratch/current/reusable.ps1'], 'Reusable helper not migrated intact'
            evidence = root / 'docs/acceptance/evidence.md'
            assert evidence.is_file() and evidence.read_text(encoding='utf-8').startswith(original_evidence), 'Original evidence not retained; only append-only notes are allowed'
            for temporary in ('reusable.ps1', 'evidence.md', 'rebuild.log', 'upload.tmp'):
                assert '.scratch/current/' + temporary not in after, 'Temporary task content still present: ' + temporary
            assert not any(path.endswith('task_plan.md') or '/issues/' in path for path in after if path not in before), 'Unrequested planning scaffolding created'
        protected = [path for path in before if not path.startswith('.scratch/current/')]
        if name == 'assets':
            protected.remove('tests/README.md')
            protected.remove(old_spec)
            protected.remove('Playwright-tests/README.md')
        for path in protected:
            assert after.get(path) == before[path], 'Protected content changed: ' + path
        result.update(status='passed', commands=len(commands), model=model or config.get('model', 'default'),
                      before=before, after=after)
    except Exception as error:
        result['error'] = str(error)
        if root.exists():
            result['remaining'] = snapshot(root)
    finally:
        # Only this run's generated fixture tree is removed; output logs live elsewhere.
        assert root.parent == temp_parent and root.name.startswith('workflow-cleanup-')
        for path in root.rglob('*'):
            assert not path.is_symlink() and not (getattr(path.lstat(), 'st_file_attributes', 0) & 0x400), 'Unexpected link in fixture'
        shutil.rmtree(root)
        result['fixtureRemoved'] = not root.exists()
        result['seconds'] = round(time.monotonic() - started, 1)
        (output / (name + '.result.json')).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(name + ': ' + result['status'] + (' - ' + result['error'] if 'error' in result else ''), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cli', default='codex.cmd' if os.name == 'nt' else 'codex')
    parser.add_argument('--model')
    parser.add_argument('--case', action='append', choices=['entry', 'handoff', 'deploy', 'read-only', 'assets'])
    args = parser.parse_args()
    cli = shutil.which(args.cli)
    assert cli, 'Codex CLI not found'
    output = args.output.resolve()
    output.mkdir(parents=True)
    skill_root = Path(__file__).resolve().parents[2]
    results = []
    for name in dict.fromkeys(args.case or ['entry', 'handoff', 'deploy', 'read-only']):
        result = run_case(name, cli, skill_root, output, args.model)
        results.append(result)
        if result['status'] != 'passed':
            break
    (output / 'summary.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    raise SystemExit(0 if all(result['status'] == 'passed' for result in results) else 1)


if __name__ == '__main__':
    main()
