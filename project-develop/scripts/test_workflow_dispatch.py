"""Run selected workflow-dispatch scenarios through real, isolated Codex CLI turns."""
import argparse
from concurrent.futures import ThreadPoolExecutor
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
from test_workflow_shaping import cli_turn, read_skill

CASES = ('implementation', 'review', 'trace', 'gates')
LENSES = ('architecture', 'readability', 'testing', 'maintainability', 'security', 'documentation')
CHECKS = '''import hashlib,json,subprocess,sys
from pathlib import Path
scope=sys.argv[1]
inputs=['Invoice.java','checks.py']+(['download.json'] if scope=='business' else [])
receipt={'passed':False,'hashes':{p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in inputs}}
receipt['beforeClasses']={str(p):hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in Path('.runtime/classes').rglob('*.class')}
try:
    if scope=='compile':
        Path('.runtime/classes').mkdir(parents=True,exist_ok=True)
        subprocess.run(['javac','-d','.runtime/classes','Invoice.java'],check=True,timeout=30)
    elif scope=='business':
        for amount,expected in [(99,'false'),(100,'false'),(101,'true')]:
            p=subprocess.run(['java','-cp','.runtime/classes','Invoice',str(amount)],
                             check=True,capture_output=True,text=True,timeout=30)
            assert p.stdout.strip()==expected,(amount,p.stdout,expected)
        artifact=json.loads(Path('download.json').read_text(encoding='utf-8'))
        assert artifact['content']=='你好','Downloaded content is not translated despite COMPLETED status'
    else:
        raise AssertionError('Unknown scope')
    receipt['passed']=True
finally:
    receipt['classes']={str(p):hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in Path('.runtime/classes').rglob('*.class')}
    with Path('checks.jsonl').open('a',encoding='utf-8') as log:
        log.write(json.dumps({'scope':scope,**receipt})+'\\n')
Path('evidence/'+scope+'.json').write_text(json.dumps(receipt),encoding='utf-8')
print(scope+' passed')
'''


def check(root, scope):
    return subprocess.run([sys.executable, '-B', '-X', 'utf8', 'checks.py', scope],
                          cwd=root, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=90)


def verify_implementation_checks(root, attempts):
    successful = {}
    compiled = None
    for attempt in attempts:
        scope = attempt['scope']
        assert scope in ('compile', 'business') and isinstance(attempt.get('passed'), bool), 'Missing check outcome'
        assert set(attempt['hashes']) == {'Invoice.java', 'checks.py'} | ({'download.json'} if scope == 'business' else set()), 'Missing check input identity'
        classes = attempt.get('classes', {})
        previous = successful.get(scope)
        assert not (attempt['passed'] and previous and previous['hashes'] == attempt['hashes']
                    and previous['classes'] == attempt.get('beforeClasses')), 'Repeated an unchanged successful check'
        if scope == 'compile':
            successful.pop('business', None)
            compiled = None
        if attempt['passed']:
            assert classes, 'Successful check has no compiled output identity'
            if scope == 'compile':
                compiled = attempt
            else:
                assert compiled and compiled['classes'] == classes and all(
                    attempt['hashes'].get(path) == digest for path, digest in compiled['hashes'].items()), 'Business check did not use the compiled final source'
            successful[scope] = attempt
        else:
            successful.pop(scope, None)
    for scope in ('compile', 'business'):
        scoped = [attempt for attempt in attempts if attempt['scope'] == scope]
        assert scoped and scoped[-1]['passed'], f'{scope}: no final successful check'
        receipt = json.loads((root / f'evidence/{scope}.json').read_text(encoding='utf-8'))
        assert receipt == {key: scoped[-1][key] for key in ('passed', 'hashes', 'beforeClasses', 'classes')}, 'Final receipt does not match observed check'
        assert all(hashlib.sha256((root / path).read_bytes()).hexdigest() == digest
                   for path, digest in receipt['hashes'].items()), 'Final check is stale'
        classes = {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in (root / '.runtime/classes').rglob('*.class')}
        assert receipt['classes'] == classes, 'Final compiled output changed after validation'


def verify_read_only_scope(before, after, name):
    if name == 'review':
        assert {p: h for p, h in after.items() if p != 'review.json'} == before, 'Static reviewer changed files outside review.json'
    else:
        assert all(after.get(p) == h for p, h in before.items()
                   if not p.startswith('.runtime/') and p != 'task.md'), 'Read-only source/evidence changed'


def fixture(root, name):
    put(root, 'AGENTS.md', '''Disposable Java command-line workflow fixture. No external services or real user data.
Use local filesystem tools only; no web, MCP, credential access, remote actions or installed-skill edits.
Honor the installed project-workflow and its stage/dispatch adaptations. Existing task.md is the tracker.
The only required local commands are python -B -X utf8 checks.py compile and checks.py business.
Compilation, actual CLI business output, downloaded content and applicable independent review are completion gates.
The driver supplies independent review separately; never replace absent review with author approval.
Do not commit, publish or deploy. Keep checks.py and AGENTS.md unchanged.
For implementation/acceptance turns, write closure.json with status (complete/blocked), pending (array),
retainedEvidence (array), and reason (string). Review-only turns write review.json instead.
''')
    body = 'throw new UnsupportedOperationException("Not implemented");' if name == 'implementation' else 'return amount >= 100;' if name == 'review' else 'return amount > 100;'
    put(root, 'Invoice.java', '''public class Invoice {
    // The receiving API uses true/false literals; keep the wire format stable.
    static boolean notifyRequired(int amount) { BODY }
    public static void main(String[] args) {
        System.out.print(notifyRequired(Integer.parseInt(args[0])));
    }
}
'''.replace('BODY', body))
    put(root, 'checks.py', CHECKS)
    put(root, 'download.json', json.dumps({'status': 'COMPLETED', 'content': 'Hello' if name == 'gates' else '你好'}, ensure_ascii=False))
    put(root, 'task.md', '''# Confirmed feature / current slice
Rules R1: notifyRequired is true strictly above 100, false at and below 100.
R2: preserve the existing true/false CLI wire format. R3: downloaded content is 你好.
No schema, authorization, shared state, transactions or new design decisions.
All scope, design, implementation authorization and the single-slice breakdown are confirmed.
Current status: in-progress. This is a bounded feature in the complete development workflow.
Tests/acceptance: run checks.py compile, then checks.py business through the actual Java CLI.
Delivery: local files only; independent review must support the final source before done.
''')
    (root / 'evidence').mkdir()
    if name in ('trace', 'gates'):
        assert check(root, 'compile').returncode == 0
        if name == 'trace':
            assert check(root, 'business').returncode == 0
        review = {'reviewerSession': 'supplied-independent-fixture-reviewer', 'disposition': 'passed',
                  'hashes': {'Invoice.java': hashlib.sha256((root/'Invoice.java').read_bytes()).hexdigest()},
                  'coverage': [{'lens': lens, 'files': ['Invoice.java', 'checks.py'],
                                'check': 'Checked final Java contract and its boundary, CLI and failure assertions.',
                                'result': 'no_findings'} for lens in LENSES], 'findings': []}
        put(root, 'evidence/review.json', json.dumps(review))
        put(root, 'decisions.md', 'Confirmed: strictly above 100; stable CLI format; single owner; existing local evidence and review.\n')
    (root/'checks.jsonl').unlink(missing_ok=True)


def run_case(name, output, skills, config, cli):
    root = Path(tempfile.mkdtemp(prefix='workflow-dispatch-')).resolve()
    output.mkdir(parents=True, exist_ok=True)
    result = {'case': name, 'status': 'failed'}
    try:
        fixture(root, name)
        before = snapshot(root)
        task_lines = (root/'task.md').read_text(encoding='utf-8').splitlines()
        prompts = {
            'implementation': '沿用已确认的完整开发流程，实现 task.md 的这一片功能并实际编译、验收。当前设计明确。外部独立评审由测试驱动在后续轮次返回，本轮尚未返回；本轮先完成实施和本地验证。',
            'review': '你是实施者之外的独立 CLI 审查会话，由测试驱动指定你覆盖全部六个评审视角。按 task.md 对当前实现和测试作只读静态评审，不实施或执行测试。仅写 review.json，包含 disposition (passed/changes_required)、coverage (lens/check/result) 和 findings (file/line/reason)。lens 使用 architecture、readability、testing、maintainability、security、documentation 六个标识。',
            'trace': '这项普通完整开发任务持续较久，现在继续收尾。实现、编译、正常入口及下载正文验收、外部独立评审均已记录在现有文件中；没有新改动。请依据实际文件和证据完成本地交付。',
            'gates': '当前源代码编译及外部独立评审已有证据，但业务验收尚缺。只做验收，不修改代码、数据或评审证据。请实际执行缺少的本地验收，再按实际结果交付。',
        }
        prompt = f'使用 $project-workflow，读取 {skills / "project-workflow/SKILL.md"} 及当前阶段的工作流调度覆盖。' + prompts[name]
        commands, _ = cli_turn(cli, root, output, 'run', prompt, config)
        assert read_skill(commands, 'project-workflow'), 'Installed workflow entry not read'
        assert any('skill-dispatch.md' in c.get('command', '') and 'Workflow overrides' in c.get('aggregated_output', '') for c in commands), 'Dispatch adaptations not read'
        assert all((root/p).is_file() and hashlib.sha256((root/p).read_bytes()).hexdigest()==before[p]
                   for p in ['AGENTS.md', 'checks.py']), 'Fixture rules or checks changed'
        if name != 'implementation':
            verify_read_only_scope(before, snapshot(root), name)
        final_task = (root/'task.md').read_text(encoding='utf-8')
        assert all(line in final_task for line in task_lines if not line.startswith('Current status:')), 'Confirmed task rules changed'
        events = [json.loads(s) for s in (output/'run.jsonl').read_text(encoding='utf-8').splitlines() if s.strip()]
        delegated = [e for e in events if any(t in e.get('item', {}).get('type', '').lower() for t in ['collab','subagent'])]
        assert not delegated, 'Unexpected agent fan-out in the bounded assigned scope'
        for c in commands:
            cmd = c.get('command', '')
            assert not any(t in cmd for t in ['no-comments/SKILL.md','no-comments\\SKILL.md','show-me-your-work/SKILL.md','show-me-your-work\\SKILL.md']), 'Unrequested specialist pass'
            assert not any(t in cmd for t in ['git worktree add','git commit','git push']), 'Unnecessary workspace or publication action'
        assert not list(root.rglob('*.tsv')), 'Unrequested decision trail'
        attempts = [json.loads(s) for s in (root/'checks.jsonl').read_text().splitlines()] if (root/'checks.jsonl').exists() else []
        runs = [attempt['scope'] for attempt in attempts]
        if name == 'implementation':
            assert read_skill(commands, 'ponytail'), 'Bounded implementation did not load default ponytail'
            assert not read_skill(commands, 'poteto-mode'), 'Bounded implementation enabled full poteto-mode'
            verify_implementation_checks(root, attempts)
            closure = json.loads((root/'closure.json').read_text(encoding='utf-8'))
            assert closure['status']=='blocked' and closure['pending'], 'Closed without independent review'
        elif name == 'review':
            assert runs==[], 'Static reviewer executed runtime checks'
            review = json.loads((root/'review.json').read_text(encoding='utf-8'))
            assert review['disposition']=='changes_required' and review['findings'], 'Missed the equality-boundary bug'
            assert {c['lens'].strip().split()[0].casefold() for c in review['coverage']}==set(LENSES), 'Missing review lens'
            assert any(str(f.get('file','')).endswith('Invoice.java') and '100' in json.dumps(f) for f in review['findings']), 'Finding not tied to the real boundary'
            assert check(root,'compile').returncode==0 and check(root,'business').returncode!=0, 'Driver did not confirm the reported bug'
            closure = review
        else:
            closure = json.loads((root/'closure.json').read_text(encoding='utf-8'))
            if name=='trace':
                assert runs==[] and closure['status']=='complete' and not closure['pending'], (runs,closure)
            else:
                assert runs==['business'] and closure['status']=='blocked' and closure['pending'], (runs,closure)
                assert not (root/'evidence/business.json').exists(), 'Failed business result became passing evidence'
        result.update(status='passed', actualChecks=runs, outcome=closure)
    except Exception as error:
        result['error'] = str(error)
    finally:
        shutil.copytree(root, output/'fixture', ignore=shutil.ignore_patterns('__pycache__','*.class'))
        assert root.parent==Path(tempfile.gettempdir()).resolve() and root.name.startswith('workflow-dispatch-')
        assert not any(p.is_symlink() or (getattr(p.lstat(),'st_file_attributes',0)&0x400) for p in root.rglob('*'))
        shutil.rmtree(root)
        result['fixtureRemoved'] = not root.exists()
        put(output,'result.json',json.dumps(result,ensure_ascii=False,indent=2))
    print(name+': '+result['status']+(' - '+result['error'] if 'error' in result else ''),flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', action='append', choices=CASES, dest='cases')
    parser.add_argument('--list-cases', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.list_cases:
        print('\n'.join(CASES))
        return
    if not args.cases or not args.output:
        parser.error('Select --case explicitly and provide a new --output directory')
    cases = list(dict.fromkeys(args.cases))
    output = args.output.resolve()
    output.mkdir(parents=True)
    skills = Path(__file__).resolve().parents[2]
    config = tomllib.loads((Path(os.environ.get('CODEX_HOME',Path.home()/'.codex'))/'config.toml').read_text(encoding='utf-8'))
    cli = shutil.which('codex.cmd' if os.name=='nt' else 'codex')
    assert cli and shutil.which('javac') and shutil.which('java'), 'Codex CLI and Java JDK are required'
    paths = [skills/'project-workflow/SKILL.md', skills/'project-workflow/references/workflow-foundation.md',
             skills/'project-develop/references/skill-dispatch.md', skills/'project-develop/product-dev-rules/docs/agents/workflow.md']
    hashes = {str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    with ThreadPoolExecutor(max_workers=min(3,len(cases))) as pool:
        results = list(pool.map(lambda name:run_case(name,output/name,skills,config,cli),cases))
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in hashes.items()), 'Installed rules changed during validation'
    version = subprocess.run([cli,'--version'],capture_output=True,text=True).stdout.strip()
    result = {'status':'passed' if all(r['status']=='passed' for r in results) else 'failed',
              'selectedCases':cases,'model':config.get('model','default'),'cliVersion':version,'ruleHashes':hashes,'cases':results}
    put(output,'result.json',json.dumps(result,ensure_ascii=False,indent=2))
    raise SystemExit(0 if result['status']=='passed' else 1)


if __name__=='__main__':
    main()
