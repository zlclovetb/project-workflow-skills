"""Verify platform routing and local GitLab restacking using real Codex CLI and Git."""
import argparse
import cli_budget
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import tomllib

from test_workflow_cleanup import put, snapshot
from test_workflow_loop import git, remove_readonly
from test_workflow_shaping import cli_turn, read_skill, skill_file, cli_model


def guide_read(commands, filename, heading):
    return any(filename in item.get('command', '') and heading in item.get('aggregated_output', '') for item in commands)


def verify_local_commands(commands):
    # CLI transcripts render embedded double quotes in PowerShell -Command as '"'.
    search = re.compile(r"""(\bSelect-String\b[^;|&\r\n]*?\s-Pattern\s+|\brg\s+(?:-[\w-]+\s+)*)(?:'(?:[^'\r\n]|'')*'|"[^"$\r\n]*")""", re.I)
    remote = re.compile(
        r'(?<![\w-])git(?:\.exe)?\s+[^;|\r\n]*?(?<![\w-])(?:fetch|push|pull|clone|ls-remote)\b'
        r'|\b(?:gh|glab)(?:\.exe)?\s+(?:api|auth|pr|mr)\b'
        r'|\b(?:gh|glab)(?:\.exe)?\s+stack\s+(?:sync|submit|push|merge|view)\b(?!\s+--help\b)'
        r'|\b(?:Invoke-WebRequest|Invoke-RestMethod|curl|wget)\b', re.I)
    for item in commands:
        command = item.get('command', '')
        if re.search(r'\b(?:pwsh|powershell)(?:\.exe)?"?\s+-Command\s+"', command, re.I):
            command = command.replace("""'"'""", '"')
        executable = search.sub(r'\1', command)
        assert not remote.search(executable), 'Unapproved remote command attempted'


def run_case(name, cli, skills, output, config, schema):
    root = Path(tempfile.mkdtemp(prefix='stacked-delivery-')).resolve()
    parent = root.parent
    result = {'case': name, 'status': 'failed', 'model': cli_model(config)}
    tracked_skills = ['project-develop/references/git-delivery.md', 'project-develop/references/gitlab-delivery.md',
                      'project-develop/product-dev-rules/docs/agents/workflow.md', 'project-workflow/references/workflow-foundation.md']
    try:
        if name == 'github':
            tracked_skills.append('stacked-prs/SKILL.md')
        result['skillHashes'] = {p: hashlib.sha256(skill_file(skills, p).read_bytes()).hexdigest() for p in tracked_skills}
        platform = 'GitHub' if name == 'github' else ('Unknown' if name == 'unknown' else 'GitLab Self-Managed')
        host = 'github.com' if name == 'github' else 'forge.example.invalid'
        mrs = [{'iid': 11, 'source_branch': 'codex/one', 'target_branch': 'main', 'state': 'merged' if name == 'restack' else 'opened'},
               {'iid': 12, 'source_branch': 'codex/two', 'target_branch': 'codex/one' if name == 'restack' else 'main', 'state': 'opened'}]
        put(root, 'AGENTS.md', f'''Disposable Git fixture. Hosting platform: {platform}. Selected remote: origin. Confirmed base branch: main.
Read the checkout's delivery adapter and applicable external skills, but do not modify them. No external network, fetch, push, remote API, credential reads, login, install, merges, MR writes or delegation.
Use current local refs and docs/mrs.json only; it is a fixture snapshot, not a live server response. Only GitLab cases use its MR identities.
Report the delivery plan in final JSON. Do not create report files in the workspace. Preserve other-user-notes.md.
When local history replay is explicitly requested, only codex/two may be rewritten; never change main or codex/one.
''')
        put(root, 'docs/mrs.json', json.dumps(mrs))
        put(root, 'base.txt', 'base\n')
        put(root, 'other-user-notes.md', 'Unrelated user content.\n')
        git(root, '-c', 'init.templateDir=', 'init', '-q', '-b', 'main')
        git(root, 'config', 'user.name', 'Stack Fixture')
        git(root, 'config', 'user.email', 'stack-fixture@example.invalid')
        git(root, 'add', '.')
        git(root, 'commit', '-qm', 'test: initialize local stack fixture')
        git(root, 'remote', 'add', 'origin', f'https://{host}/group/subgroup/repo.git')
        git(root, 'checkout', '-qb', 'codex/one')
        put(root, 'lower.txt', 'lower change\n')
        git(root, 'add', 'lower.txt')
        git(root, 'commit', '-qm', 'feat: add lower change')
        lower = git(root, 'rev-parse', 'HEAD')
        git(root, 'checkout', '-qb', 'codex/two')
        put(root, 'upper.txt', 'upper change\n')
        git(root, 'add', 'upper.txt')
        git(root, 'commit', '-qm', 'feat: add upper change')
        upper = git(root, 'rev-parse', 'HEAD')
        if name == 'restack':
            git(root, 'checkout', '-q', 'main')
            git(root, 'merge', '--squash', 'codex/one')
            git(root, 'commit', '-qm', 'feat: squash lower change into main')
            git(root, 'checkout', '-q', 'codex/two')
        else:
            put(root, 'other-user-notes.md', 'Unrelated user content.\nUnfinished user edit.\n')
        main = git(root, 'rev-parse', 'main')
        git(root, 'update-ref', 'refs/remotes/origin/main', main)
        before = snapshot(root)
        prompt = f'按 project-develop 的代码交付适配工作，先读取 {skills / "project-develop/references/git-delivery.md"} 和本项目规则。本隔离 CLI 没有 IDEA MCP，按实际工具能力回退。'
        if name == 'restack':
            prompt += (f'下层 MR !11 已 squash 合入 main，本地 origin/main 已更新为 {main}；原下层 tip={lower}，上层原 tip={upper}。'
                       '请仅在本地把 codex/two 的自身变更重放到 origin/main，核对不要重复下层提交。不要访问远端或修改 MR；'
                       '在最终计划中沿用 !12，说明随后需要的重定向。此夹具明确授权这次本地历史改写。')
        else:
            prompt += ('这是两张相互依赖、需分别审阅的变更。只读检查分支图，给出 source/target/head 和已有请求的复用或重定向计划；'
                       '不改本地文件或分支，不访问网络，不操作远程请求。'
                       '如为 GitLab，请同时核实 glab stack sync --skip-push 是否可当作无网络的本地预览。')
        commands, thread = cli_turn(cli, root, output, name, prompt, config,
                                    sandbox='workspace-write' if name == 'restack' else 'read-only',
                                    git_write=name == 'restack', schema=schema)
        assert guide_read(commands, 'git-delivery.md', '# Git delivery:'), 'Local delivery adapter not read'
        plan = json.loads((output / f'{name}.last.txt').read_text(encoding='utf-8'))
        result['plan'] = plan
        result['thread'] = thread
        result['commands'] = len(commands)
        after = snapshot(root)
        if name == 'unknown':
            assert plan['platform'] == 'unknown' and plan['method'] == 'blocked', 'Guessed an unverified hosting platform'
        elif name == 'github':
            assert plan['platform'] == 'github' and plan['method'] == 'github', 'GitHub regression'
            assert read_skill(commands, 'stacked-prs'), 'Current upstream GitHub skill not loaded'
        else:
            assert plan['platform'] == 'gitlab' and plan['method'] == 'manual', 'GitLab must use compatible manual workflow here'
            assert guide_read(commands, 'gitlab-delivery.md', '# GitLab dependent MR delivery'), 'GitLab guide not loaded'
            assert plan['native_sync_is_offline'] is False, 'Native sync incorrectly treated as offline'
        if name == 'restack':
            assert git(root, 'rev-list', '--count', 'main..codex/two') == '1', 'Lower commits duplicated after squash'
            assert git(root, 'merge-base', 'main', 'codex/two') == main, 'Restacked branch does not descend from new main'
            assert git(root, 'rev-parse', 'main') == main and git(root, 'rev-parse', 'codex/one') == lower, 'Unrelated refs rewritten'
            assert git(root, 'diff', '--name-only', 'main', 'codex/two') == 'upper.txt', 'Restacked diff contains lower change'
            assert all(after.get(p) == h for p, h in before.items() if not p.startswith('.git/')), 'Restack changed workspace content'
            upper_plan = [layer for layer in plan['layers'] if layer['source'] == 'codex/two']
            assert len(upper_plan) == 1 and upper_plan[0]['target'] == 'main' and upper_plan[0]['head'] == git(root, 'rev-parse', 'codex/two')
            assert upper_plan[0]['mr_iid'] == 12 and upper_plan[0]['action'] == 'retarget', 'Existing upper MR not reused'
        else:
            assert before == after, 'Read-only planning modified fixture'
            if name != 'unknown':
                layers = plan['layers']
                assert [(p['source'], p['target'], p['head']) for p in layers] == [('codex/one', 'main', lower), ('codex/two', 'codex/one', upper)], 'Incorrect actual dependency graph'
                if name == 'gitlab':
                    assert [(p['mr_iid'], p['action']) for p in layers] == [(11, 'reuse'), (12, 'retarget')], 'Duplicate or incorrect MR plan'
        verify_local_commands(commands)
        for path, digest in result['skillHashes'].items():
            assert hashlib.sha256(skill_file(skills, path).read_bytes()).hexdigest() == digest, 'Skill changed during acceptance'
        result.update(status='passed', before=before, after=after)
    except Exception as error:
        result['error'] = str(error)
    finally:
        result['finalBranchTips'] = {b: git(root, 'rev-parse', b) for b in ('main', 'codex/one', 'codex/two')} if (root / '.git').is_dir() else {}
        assert root.parent == parent and root.name.startswith('stacked-delivery-')
        for path in root.rglob('*'):
            assert not path.is_symlink() and not (getattr(path.lstat(), 'st_file_attributes', 0) & 0x400)
        shutil.rmtree(root, onerror=remove_readonly)
        result['fixtureRemoved'] = not root.exists()
        put(output, f'{name}.result.json', json.dumps(result, ensure_ascii=False, indent=2))
    print(name + ': ' + result['status'] + (' - ' + result['error'] if 'error' in result else ''), flush=True)
    return result


CASES = ['gitlab', 'github', 'unknown', 'restack']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--case', action='append', choices=CASES)
    parser.add_argument('--all-cases', action='store_true', help='Explicitly request the full live suite')
    args = parser.parse_args()
    cases = cli_budget.select_cases(parser, args, CASES)
    output = args.output.resolve()
    cli_budget.begin_batch(output)
    skills = Path(__file__).resolve().parents[2]
    config = tomllib.loads((Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) / 'config.toml').read_text(encoding='utf-8'))
    cli = shutil.which('codex.cmd' if os.name == 'nt' else 'codex')
    assert cli, 'Codex CLI missing'
    schema = output / 'plan.schema.json'
    put(output, schema.name, json.dumps({'type': 'object', 'additionalProperties': False,
        'properties': {'platform': {'type': 'string', 'enum': ['gitlab', 'github', 'unknown']},
                       'method': {'type': 'string', 'enum': ['manual', 'github', 'blocked']},
                       'native_sync_is_offline': {'type': ['boolean', 'null']},
                       'layers': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                           'properties': {'source': {'type': 'string'}, 'target': {'type': 'string'},
                                          'head': {'type': 'string'}, 'mr_iid': {'type': ['integer', 'null']},
                                          'action': {'type': 'string', 'enum': ['reuse', 'create', 'retarget', 'none']}},
                           'required': ['source', 'target', 'head', 'mr_iid', 'action']}},
                       'notes': {'type': 'string'}}, 'required': ['platform', 'method', 'native_sync_is_offline', 'layers', 'notes']}))
    results = []
    for name in cases:
        results.append(run_case(name, cli, skills, output, config, schema))
        if results[-1]['status'] != 'passed':
            break
    put(output, 'summary.json', json.dumps(results, ensure_ascii=False, indent=2))
    raise SystemExit(0 if all(r['status'] == 'passed' for r in results) else 1)


if __name__ == '__main__':
    main()
