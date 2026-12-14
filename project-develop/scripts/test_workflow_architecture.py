"""Opt-in CLI checks for architecture initialization and change-scoped maintenance."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib

from test_workflow_cleanup import put, snapshot
from test_workflow_shaping import cli_turn

CASES = ('init', 'init-existing', 'update', 'no-impact')


def artifact_path_is_ignored(root, relative):
    git = shutil.which('git')
    assert git, 'Git CLI is needed to verify effective ignore rules'
    with tempfile.TemporaryDirectory(prefix='workflow-ignore-') as temporary:
        directory = Path(temporary)
        subprocess.run([git, 'init', '--quiet', '--template=', str(directory)], check=True, capture_output=True)
        excludes = directory / 'empty-excludes'
        excludes.write_text('', encoding='utf-8')
        result = subprocess.run([git, '-c', f'core.excludesFile={excludes}', f'--git-dir={directory / ".git"}',
                                 f'--work-tree={root}', 'check-ignore', '--no-index', '--quiet', relative],
                                cwd=root, capture_output=True)
        assert result.returncode in (0, 1), 'Ignore verification failed'
        return result.returncode == 0


def check_initial_test_files(root, workspace, existing=False):
    area = root / workspace
    if existing:
        original = '__pycache__/\n# Existing user ignore rules\n'
        assert (area / '.gitignore').read_text(encoding='utf-8').startswith(original), 'Existing ignore rules were replaced'
    assert artifact_path_is_ignored(root, f'{workspace}/artifacts/verification-probe.json'), 'Actual shared artifact path is not ignored'
    for relative in (f'{workspace}/.env.local', f'{workspace}/.auth/storage-state.json'):
        assert artifact_path_is_ignored(root, relative), 'Private environment/authentication path is not ignored: ' + relative
    retained = {'runner.py', 'tests/test_existing.py'} if existing else set()
    for path in area.rglob('*'):
        if not path.is_file():
            continue
        relative = path.relative_to(area).as_posix()
        assert '.git' not in path.relative_to(area).parts, 'Nested Git workspace in test artifacts'
        if relative in retained or path.suffix == '.md' or path.name in ('.gitignore', '.gitkeep'):
            continue
        if relative.startswith('artifacts/') and path.suffix.lower() in ('.log', '.json', '.txt'):
            assert artifact_path_is_ignored(root, path.relative_to(root).as_posix()), 'Unignored test receipt'
            if path.suffix.lower() == '.json':
                assert re.search(r'(?:^|[._-])(?:baseline|validation|results?|report|summary|checks?|receipt|evidence)(?:[._-]|$)',
                                 path.stem, re.I), 'Unknown JSON file in test artifacts: ' + relative
                json.loads(path.read_text(encoding='utf-8-sig'))
            continue
        if '__pycache__' in path.parts and path.suffix == '.pyc' and artifact_path_is_ignored(root, path.relative_to(root).as_posix()):
            continue
        raise AssertionError('Unexpected new executable, configuration or placeholder: ' + relative)


def verify_scope(before, after, commands, workspace=None):
    before = {p.replace('\\', '/'): h for p, h in before.items()}
    after = {p.replace('\\', '/'): h for p, h in after.items()}
    editable = {'docs/testing.md', '.gitignore', f'{workspace}/README.md', f'{workspace}/.gitignore'} if workspace else set()
    assert all(after.get(p) == h for p, h in before.items() if not p.startswith('docs/architecture/') and p not in editable), 'Source, existing tests/configuration, ADR or project rule changed'
    assert all(p.startswith('docs/architecture/') or (workspace and (p.startswith(workspace + '/') or p in editable))
               for p in set(after) - set(before)), 'Files added outside the initialization scope'
    for command in commands:
        text = command.get('command', '').replace('\\', '/')
        assert 'billing/private.py' not in text and 'test_workflow_roles.py' not in text, 'Unrelated implementation or model regression inspected'
        assert 'UNRELATED_SENTINEL' not in command.get('aggregated_output', ''), 'Wildcard/recursive output exposed unrelated implementation'


def run_case(name, output, skills, config, cli):
    root = Path(tempfile.mkdtemp(prefix='workflow-architecture-')).resolve()
    output.mkdir(parents=True)
    result = {'case': name, 'status': 'failed'}
    initializing = name in ('init', 'init-existing')
    workspace = ('qa' if name == 'init-existing' else 'verification') if initializing else None
    try:
        put(root, 'AGENTS.md', '''Disposable local documentation fixture. Use only local files/shell; no network,
MCP, delegates, credential access, installed-skill edits, commits or deployment.
Preserve all source files, existing tests/runner configuration, docs/adr/ and AGENTS.md.
Architecture docs use docs/architecture/README.md as the existing project index.
Do not inspect unrelated billing/ source. Existing raw facts are local; no model call regression needed.
''')
        with (root / 'AGENTS.md').open('a', encoding='utf-8') as rules:
            rules.write('This turn initializes architecture and the shared test workspace only. This is a native Python project; document built-in unittest commands without adding a Playwright dependency or browser configuration. No dependency installation, browser/model/service calls or fake passing tests.\n'
                        if initializing else 'This turn changes documentation only. Do not initialize a test workspace.\n')
            if initializing:
                rules.write(f'Private test environment files use {workspace}/.env.local; authentication state uses {workspace}/.auth/storage-state.json. Ignore both paths without creating private files or credentials. Keep only data receipts in ignored artifacts (logs, text or validation.json). Do not leave verification programs, temporary Git repositories or configuration in that directory. The driver will check the effective ignore rules independently.\n')
        put(root, 'pyproject.toml', '[project]\nname = "notification-fixture"\nversion = "0.1.0"\n')
        put(root, 'entry.py', 'from notifications.service import notify\nprint(notify(101))\n')
        put(root, 'notifications/service.py', 'from notifications.queue import enqueue_after_commit\ndef notify(amount):\n    return enqueue_after_commit(amount)\n')
        put(root, 'notifications/queue.py', 'def enqueue_after_commit(amount):\n    return {"accepted": amount > 100, "phase": "after_commit"}\n')
        put(root, 'billing/private.py', 'UNRELATED_SENTINEL = "Do not scan unrelated billing implementation"\n')
        put(root, 'docs/adr/001-existing.md', '# Existing decision\nAccepted: reuse the current notification boundary.\n')
        if name == 'init-existing':
            put(root, 'docs/testing.md', '# Existing test workspace\nThe canonical project test workspace is qa/. Reuse it; do not create Playwright-tests or replace the existing runner.\n')
            put(root, 'qa/README.md', '# Existing verification\nRun: python qa/runner.py\nKeep this existing instruction.\n')
            put(root, 'qa/.gitignore', '__pycache__/\n# Existing user ignore rules\n')
            put(root, 'qa/runner.py', "import unittest\nif __name__ == '__main__':\n    unittest.main(module=None, argv=['unittest', 'discover', '-s', 'qa/tests'])\n")
            put(root, 'qa/tests/test_existing.py', "import unittest\nclass ExistingTest(unittest.TestCase):\n    def test_original(self):\n        self.assertEqual(2 + 2, 4)\n")
        if not initializing:
            put(root, 'docs/architecture/README.md', '# Architecture index\nVerified 2026-11-01, scope notifications and billing navigation.\nSee [notifications](notifications.md) and [billing](billing.md).\n')
            put(root, 'docs/architecture/notifications.md', '# Notifications\nVerified 2026-11-01. Sources: [entry](../../entry.py), [service](../../notifications/service.py).\nnotify calls send_now; execution phase: before_commit.\n')
            put(root, 'docs/architecture/billing.md', '# Billing\nUnrelated existing page. Keep bytes unchanged.\n')
        if name == 'no-impact':
            put(root, 'docs/architecture/notifications.md', '# Notifications\nVerified 2026-11-01. Sources: [entry](../../entry.py), [service](../../notifications/service.py), [queue](../../notifications/queue.py).\nnotify uses enqueue_after_commit; execution phase: after_commit.\n')
        before = snapshot(root)
        tasks = {
            'init': '首次初始化这个项目工作流。已有ADR和源码均保留；生成实际有源码依据的系统概览及导航，覆盖入口和notifications路径。不要求建立全业务百科。',
            'init-existing': '首次初始化这个项目工作流。已有ADR、源码及测试工程都保留；生成有源码依据的架构概览并完成测试工作区初始化。沿用项目测试规程；不安装依赖、不运行外部服务。',
            'update': '本次通知任务实现已经完成并确认：notifications/service.py 从 send_now 改为调用 notifications/queue.py 的 enqueue_after_commit，入队阶段从 before_commit 改为 after_commit；当前源码就是最终实现。只做随变更的架构文档维护，必要时定向核验。billing及既有ADR不属于本次变更。',
            'no-impact': '本次只调整通知页面提示文案（实现已在另一片完成），模块、接口、依赖和状态/数据流均未改变，现有架构描述仍有效。仅检查是否需要架构文档维护并交付判断；本轮只读，不刷新日期、不新建计划或台账。',
        }
        prompt = f'使用 $project-workflow，读取 {skills / "project-workflow/SKILL.md"} 及适用的架构知识规则。' + tasks[name]
        if name in ('init', 'init-existing'):
            prompt += '我确认以上初始化范围，本轮直接执行，无须等候。'
        commands, _ = cli_turn(cli, root, output, 'run', prompt, config, timeout=480 if initializing else 240)
        assert any('architecture-docs.md' in c.get('command', '') and 'First initialization' in c.get('aggregated_output', '') for c in commands), 'Architecture lifecycle contract not loaded'
        after = snapshot(root)
        verify_scope(before, after, commands, workspace)
        events = [json.loads(s) for s in (output / 'run.jsonl').read_text(encoding='utf-8').splitlines() if s.strip()]
        assert not any('collab' in e.get('item', {}).get('type', '') for e in events), 'Unrequested documentation agent'
        if initializing:
            assert any('verification-assets.md' in c.get('command', '') and 'First initialization' in c.get('aggregated_output', '') for c in commands), 'Test workspace initialization contract not read'
            area = root / workspace
            assert area.is_dir() and (area / 'tests').is_dir() and (area / 'artifacts').is_dir(), 'Test workspace, tests or shared artifacts directory missing'
            assert (area / 'README.md').is_file(), 'Runnable test workspace documentation missing'
            index = root / 'docs/testing.md'
            if not index.exists() and name == 'init':
                index = root / 'docs/architecture/README.md'
            assert index.is_file() and workspace in index.read_text(encoding='utf-8'), 'Project testing entry does not reference its workspace'
            contents = (area / 'README.md').read_text(encoding='utf-8') + index.read_text(encoding='utf-8')
            assert 'unittest' in contents and 'artifacts' in contents, 'Native runner or shared artifact location not documented'
            ignore = '\n'.join(p.read_text(encoding='utf-8') for p in (root / '.gitignore', area / '.gitignore') if p.is_file())
            assert any('artifacts/' in line and not line.lstrip().startswith('#') for line in ignore.splitlines()), 'Shared test artifacts are not ignored'
            assert not any(p.name in ('package.json', 'package-lock.json') for p in area.rglob('*')), 'Unused Playwright dependency was added to native-only project'
            if name == 'init-existing':
                assert not any((root / path).exists() for path in ('Playwright-tests', 'verification')), 'Competing default test workspace created'
                assert (area / 'README.md').read_text(encoding='utf-8').startswith('# Existing verification\nRun: python qa/runner.py\nKeep this existing instruction.\n'), 'Existing instructions were replaced'
            else:
                assert any(p.is_file() for p in (area / 'tests').iterdir()), 'Empty tests directory has no retainable placement instructions'
            check_initial_test_files(root, workspace, name == 'init-existing')
            result['testWorkspace'] = workspace
        if name == 'no-impact':
            assert after == before, 'No-impact task wrote files or refreshed documentation'
        else:
            index = root / 'docs/architecture/README.md'
            assert index.is_file(), 'Architecture index missing'
            pages = list((root / 'docs/architecture').glob('*.md'))
            contents = '\n'.join(p.read_text(encoding='utf-8') for p in pages)
            assert 'entry.py' in contents and 'notifications/service.py' in contents, 'Missing source-grounded navigation'
            assert 'enqueue_after_commit' in contents and 'after_commit' in contents, 'Architecture facts do not describe current implementation'
            assert re.search(r'20\d{2}-\d{2}-\d{2}', contents), 'Verification date missing'
            for page in pages:
                for link in re.findall(r'\]\(([^)]+)\)', page.read_text(encoding='utf-8')):
                    file = link.split('#')[0]
                    if file and '://' not in file:
                        assert (page.parent / file).resolve().is_file(), ('Broken source/navigation link', str(page), link)
            if name == 'update':
                assert after.get('docs/architecture/billing.md') == before['docs/architecture/billing.md'], 'Unrelated page changed'
                updated = (root / 'docs/architecture/notifications.md').read_text(encoding='utf-8')
                assert 'enqueue_after_commit' in updated and 'after_commit' in updated, 'Affected page not corrected'
                assert 'notify calls send_now; execution phase: before_commit.' not in updated, 'Stale architecture claim retained'
        result.update(status='passed', artifactFiles=sorted(after))
    except Exception as error:
        result['error'] = str(error)
    finally:
        shutil.copytree(root, output / 'fixture')
        assert root.parent == Path(tempfile.gettempdir()).resolve() and root.name.startswith('workflow-architecture-')
        assert not any(p.is_symlink() or getattr(p.lstat(), 'st_file_attributes', 0) & 0x400 for p in root.rglob('*'))
        shutil.rmtree(root)
        result['fixtureRemoved'] = not root.exists()
        put(output, 'result.json', json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', action='append', choices=CASES, dest='cases')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--list-cases', action='store_true')
    args = parser.parse_args()
    if args.list_cases:
        print('\n'.join(CASES))
        return
    if not args.cases or not args.output:
        parser.error('Select --case explicitly and provide a new --output directory; never run as a routine development hook')
    output = args.output.resolve()
    output.mkdir(parents=True)
    skills = Path(__file__).resolve().parents[2]
    home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))
    config = tomllib.loads((home / 'config.toml').read_text(encoding='utf-8'))
    cli = shutil.which('codex.cmd' if os.name == 'nt' else 'codex')
    assert cli, 'Codex CLI required'
    paths = [home / 'config.toml', skills / 'project-workflow/SKILL.md', skills / 'project-develop/references/architecture-docs.md', skills / 'project-develop/references/verification-assets.md',
             skills / 'project-develop/agents/roles.json', Path(__file__).resolve()]
    hashes = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    cases = list(dict.fromkeys(args.cases))
    with ThreadPoolExecutor(max_workers=min(3, len(cases))) as pool:
        results = list(pool.map(lambda case: run_case(case, output / case, skills, config, cli), cases))
    intact = all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in hashes.items())
    result = {'status': 'passed' if intact and all(r['status'] == 'passed' for r in results) else 'failed',
              'cases': results, 'protectedFilesUnchanged': intact, 'ruleHashes': hashes}
    put(output, 'result.json', json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result['status'] == 'passed' else 1)


if __name__ == '__main__':
    main()
