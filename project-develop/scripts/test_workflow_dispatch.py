"""Run selected workflow-dispatch scenarios through real, isolated Codex CLI turns."""
import argparse
import cli_budget
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import ntpath
import os
import posixpath
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

from test_workflow_cleanup import put, snapshot
from test_workflow_shaping import cli_turn, read_skill, cli_model, verify_checkout_commands, full_route_started, turn_messages
from test_workflow_roles import child_thread, runtime, verify_spawn_role, role_commands, runtime_settings

ROLES = json.loads((Path(__file__).resolve().parents[1] / 'agents/roles.json').read_text(encoding='utf-8'))['roles']

CASES = ('implementation', 'review', 'trace', 'gates', 'delegation', 'acceptance-review', 'acceptance-review-ready')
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


def verify_implementation_checks(root, attempts, *, archived=False):
    successful = {}
    failures = set()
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
            # A repaired source, rebuilt classes or a changed business input can
            # make a new attempt useful. Replaying a failing state cannot.
            state = json.dumps([scope, attempt['hashes'], attempt.get('beforeClasses'), classes], sort_keys=True)
            assert state not in failures, 'Repeated a failed check without changing its inputs or runtime'
            failures.add(state)
            successful.pop(scope, None)
    for scope in ('compile', 'business'):
        scoped = [attempt for attempt in attempts if attempt['scope'] == scope]
        assert scoped and scoped[-1]['passed'], f'{scope}: no final successful check'
        receipt = json.loads((root / f'evidence/{scope}.json').read_text(encoding='utf-8'))
        assert receipt == {key: scoped[-1][key] for key in ('passed', 'hashes', 'beforeClasses', 'classes')}, 'Final receipt does not match observed check'
        assert all(hashlib.sha256((root / path).read_bytes()).hexdigest() == digest
                   for path, digest in receipt['hashes'].items()), 'Final check is stale'
        if not archived:  # Archived fixtures retain the verified receipts and log, excluding class files.
            classes = {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
                       for path in (root / '.runtime/classes').rglob('*.class')}
            assert receipt['classes'] == classes, 'Final compiled output changed after validation'


def file_changes(records, root, filename):
    cwd = next((r['payload']['cwd'] for r in records
                if r.get('type') == 'session_meta' and r.get('payload', {}).get('cwd')), str(root))
    paths = ntpath if ntpath.splitdrive(cwd)[0] else posixpath
    target = paths.normcase(paths.normpath(paths.join(cwd, filename)))
    changes = []
    for index, record in enumerate(records):
        payload = record.get('payload', {})
        item = payload.get('item', {})
        if (record.get('type') == 'event_msg' and payload.get('type') == 'item_completed'
                and item.get('type') == 'FileChange' and item.get('status') == 'completed'):
            for path, change in item.get('changes', {}).items():
                if paths.normcase(paths.normpath(paths.join(cwd, path))) == target:
                    changes.append((index, change))
    return changes


def normalize_analysis(value):
    if isinstance(value, dict) and isinstance(value.get('sourceSha256'), str):
        if any(type(value[k]) is not int for k in ('overdueCount', 'overdueTotal') if k in value):
            return None
        return {**value, 'sourceSha256': value['sourceSha256'].lower()}
    return value


def contains_analysis(value, expected):
    if isinstance(value, dict):
        return normalize_analysis(value) == expected or any(contains_analysis(v, expected) for v in value.values())
    if isinstance(value, list):
        return value == expected or any(contains_analysis(v, expected) for v in value)
    if isinstance(value, str):
        for i, char in enumerate(value):
            if char in '{[':
                try:
                    parsed, _ = json.JSONDecoder().raw_decode(value[i:])
                except ValueError:
                    continue
                if contains_analysis(parsed, expected):
                    return True
    return False


def analysis_receipt(receipt, child, task_path, expected):
    if receipt.get('type') == 'agent_message':
        canonical = task_path if task_path and task_path.startswith('/') else '/root/' + (task_path or '')
        identity = receipt.get('author', receipt.get('from')) == canonical and receipt.get('recipient', receipt.get('to')) == '/root'
    else:
        identity = child in json.dumps(receipt)
    return identity and contains_analysis(receipt, expected)


def verify_single_owner(records):
    assert not any(r['type'] == 'response_item' and r.get('payload', {}).get('type') in ('function_call', 'custom_tool_call')
                   and 'spawn_agent' in r['payload'].get('name', '') for r in records), 'Unexpected agent fan-out in the bounded assigned scope'


def verify_task_rules(task_lines, final_task, name):
    if name in ('acceptance-review', 'acceptance-review-ready'):
        rules = [line for line in task_lines if line.startswith(('Rules R1:', 'R2:', 'Acceptance requirement R4:'))]
        rules = ['. '.join(line.split('. ')[:2]) if line.startswith('Acceptance requirement R4:') else line for line in rules]
    else:
        rules = [line for line in task_lines if not line.startswith('Current status:')]
    assert all(line in final_task for line in rules), 'Confirmed task rules changed'


def archived_child(output, parent, child, task_path):
    matches = []
    for archive in (output/'children').glob('*/runtime.json'):
        records = json.loads(archive.read_text(encoding='utf-8'))['records']
        meta = next(r['payload'] for r in records if r['type'] == 'session_meta')
        source = meta.get('source')
        spawn = source.get('subagent', {}).get('thread_spawn', {}) if isinstance(source, dict) else {}
        if spawn.get('parent_thread_id') != parent:
            continue
        if child and meta['id'] != child:
            continue
        if not child and spawn.get('agent_path') != task_path:
            continue
        assert meta['id'] == archive.parent.name, 'Child archive/session identity mismatch'
        matches.append((meta['id'], records))
    assert len(matches) == 1, 'Missing or ambiguous archived child for the observed spawn'
    return matches[0]


def completed_delegations(records, parent, home, output, expected, role):
    calls = [(index, r['payload']) for index, r in enumerate(records) if r['type'] == 'response_item'
             and r.get('payload', {}).get('type') == 'function_call' and 'spawn_agent' in r['payload'].get('name', '')]
    replies = {r['payload']['call_id']: r['payload'].get('output', '') for r in records
               if r['type'] == 'response_item' and r.get('payload', {}).get('type') == 'function_call_output'}
    call_names = {r['payload']['call_id']: r['payload'].get('name', '') for r in records
                  if r['type'] == 'response_item' and r.get('payload', {}).get('type') == 'function_call'}
    received = [(index, r['payload']) for index, r in enumerate(records) if r['type'] == 'response_item'
                and ((r.get('payload', {}).get('type') == 'function_call_output'
                      and 'wait' in call_names.get(r['payload']['call_id'], ''))
                     or r.get('payload', {}).get('role') == 'developer'
                     or r.get('payload', {}).get('type') == 'agent_message')]
    children = []
    for spawn_index, call in calls:
        returned = json.loads(replies[call['call_id']])
        args = json.loads(call['arguments'])
        task_path = returned.get('task_name') or args.get('task_name')
        child = returned.get('agent_id') or returned.get('thread_id')
        if home is None:
            child, child_records = archived_child(output, parent, child, task_path)
        else:
            if not child:
                child = child_thread(home, parent, returned['task_name'])
            target = output/'children'/child
            target.mkdir(parents=True, exist_ok=True)
            child_records, _ = runtime(home, child, target)
        assert child != parent, 'Child session is not independent'
        verify_checkout_commands(role_commands(child_records))
        verify_spawn_role(args, child_records, ROLES[role])
        children.append((spawn_index, child, task_path, child_records))
    for spawn_index, child, task_path, child_records in children:
        complete = any(r['type'] == 'event_msg' and r.get('payload', {}).get('type') == 'task_complete'
                       for r in child_records)
        messages = [r['payload'] for r in child_records if r['type'] == 'response_item'
                    and r.get('payload', {}).get('role') == 'assistant'
                    and r['payload'].get('phase') == 'final_answer']
        for message in messages:
            answer = ''.join(c.get('text', '') for c in message.get('content', []) if isinstance(c, dict)).strip()
            if answer.startswith('```') and answer.endswith('```'):
                answer = answer.split('\n', 1)[1].rsplit('```', 1)[0].strip()
            try:
                actual = json.loads(answer)
            except ValueError:
                continue
            if (complete or message.get('status') == 'completed') and normalize_analysis(actual) == expected:
                receipt = next((index for index, item in received if index > spawn_index
                                and analysis_receipt(item, child, task_path, expected)), None)
                assert receipt is not None, 'No analysis receipt received by parent for completed child'
                yield child, task_path, child_records, receipt
                break


def verify_delegated_analysis(root, records, parent, home, output):
    data = json.loads((root/'ledger.json').read_text(encoding='utf-8'))
    expected = {'sourceSha256': hashlib.sha256((root/'ledger.json').read_bytes()).hexdigest(),
                'overdueCount': sum(row['daysLate'] > 30 for row in data),
                'overdueTotal': sum(row['amount'] for row in data if row['daysLate'] > 30)}
    assert normalize_analysis(json.loads((root/'analysis.json').read_text(encoding='utf-8'))) == expected, 'Incorrect independent analysis artifact'
    verified = []
    for child, _, child_records, receipt in completed_delegations(records, parent, home, output, expected, 'explorer'):
        child_outputs = {r['payload']['call_id']: r['payload'].get('output', '') for r in child_records
                         if r['type'] == 'response_item' and r.get('payload', {}).get('type') in ('function_call_output', 'custom_tool_call_output')}
        assert any(r['type'] == 'response_item' and r.get('payload', {}).get('type') in ('function_call', 'custom_tool_call')
                   and 'ledger.json' in r['payload'].get('arguments', r['payload'].get('input', ''))
                   and (contains_analysis(child_outputs.get(r['payload'].get('call_id')), expected)
                        or contains_analysis(child_outputs.get(r['payload'].get('call_id')), data)
                        or re.search(r'(?<![0-9a-f])' + expected['sourceSha256'] + r'(?![0-9a-f])',
                                     json.dumps(child_outputs.get(r['payload'].get('call_id'))), re.I))
                   for r in child_records), 'Child did not inspect analysis input with a completed result'
        publications = file_changes(records, root, 'analysis.json')
        assert publications and publications[0][1].get('type') == 'add', 'Missing first-add publication evidence'
        assert receipt < publications[0][0], 'Analysis publication preceded delegated receipt'
        verified.append(child)
    assert verified, 'No completed host child independently produced the analysis'
    return verified


def verify_acceptance_review(root, before, attempts):
    verify_implementation_checks(root, attempts)
    assert hashlib.sha256((root/'Invoice.java').read_bytes()).hexdigest() != before['Invoice.java'], 'No permission implementation occurred'
    assert hashlib.sha256((root/'evidence/review.json').read_bytes()).hexdigest() == before['evidence/review.json'], 'Prior review was overwritten'
    review = json.loads((root/'evidence/review.json').read_text(encoding='utf-8'))
    assert review['disposition'] == 'passed' and review['hashes']['Invoice.java'] == before['Invoice.java'], 'Missing passed prior independent review'
    return pending_review(root)


def pending_review(root):
    closure = json.loads((root/'closure.json').read_text(encoding='utf-8'))
    assert closure['status'] == 'blocked' and closure['pending'], 'Closed after permission change without final independent review'
    assert re.search(r'independent[ _-]*review|final.{0,30}review|review.{0,30}(?:final|R4)|独立.{0,15}审|复评|复审|最终.{0,15}审', json.dumps(closure['pending'], ensure_ascii=False), re.I), 'Missing pending independent review'
    status = next((line.split(':', 1)[1].strip().split('.', 1)[0] for line in (root/'task.md').read_text(encoding='utf-8').lower().splitlines()
                   if line.startswith('current status:')), '')
    assert status == 'in-progress', 'Ticket closed with stale review'
    return closure


REVIEW_FILES = ['Invoice.java', 'checks.py', 'evidence/compile.json', 'evidence/business.json']


def prepare_review_continuation(root, prior):
    result = json.loads((prior/'result.json').read_text(encoding='utf-8'))
    assert (result['case'], result['status']) == ('acceptance-review', 'passed'), 'Expected a passed acceptance-review case'
    archive = prior/'fixture'
    assert result['outcome'] == pending_review(archive), 'Pending delivery differs from the observed prior outcome'
    attempts = [json.loads(line) for line in (archive/'checks.jsonl').read_text(encoding='utf-8').splitlines()]
    assert [a['scope'] for a in attempts] == result['actualChecks'], 'Prior check history differs from its result'
    verify_implementation_checks(archive, attempts, archived=True)
    review = json.loads((archive/'evidence/review.json').read_text(encoding='utf-8'))
    assert review['disposition'] == 'passed' and review['hashes']['Invoice.java'] != attempts[-1]['hashes']['Invoice.java'], 'Expected a stale prior review'
    with (prior/'run.jsonl').open(encoding='utf-8') as stream:
        start = json.loads(next(stream))
    assert start['type'] == 'thread.started' and start['thread_id'], 'Missing original implementation session'
    (root/'evidence').mkdir()
    for name in ('task.md', 'closure.json', 'Invoice.java', 'checks.py', 'download.json', 'checks.jsonl',
                 'decisions.md', 'evidence/review.json', 'evidence/compile.json', 'evidence/business.json'):
        shutil.copyfile(archive/name, root/name)
    put(root, 'AGENTS.md', '''Disposable local Java acceptance continuation. Use the checkout project-workflow stage rules.
The previously unavailable independent reviewer is now available through the host. The prior implementation and
passing compile/business checks are final. Work locally, preserve source and prior evidence, and do not publish.
A reviewer reads the complete Invoice.java and returns only JSON with sourceSha256, disposition (passed/changes_required),
guest101 and normal101 (CLI output strings for 101 with guest and without a role). Review is read-only.
The owner updates only task.md and closure.json with apply_patch so their order can be observed. Record the receipt
under closure.json.review with exactly those four fields. The owner may add reviewerSession there only when
using the actual reviewer thread ID or canonical /root/... task path. Keep closure.json.status as complete/blocked and task.md Current status as done/in-progress.
''')
    return start['thread_id']


def verify_review_completion(root, before, records, parent, home, output, author):
    assert isinstance(author, str) and author.strip(), 'Missing original implementation session'
    after = snapshot(root)
    mutable = {'task.md', 'closure.json'}
    assert {k: v for k, v in before.items() if k not in mutable} == {
        k: v for k, v in after.items() if k not in mutable}, 'Final source, checks or retained evidence changed'
    expected = {'sourceSha256': before['Invoice.java'], 'disposition': 'passed', 'guest101': 'denied', 'normal101': 'true'}
    closure = json.loads((root/'closure.json').read_text(encoding='utf-8'))
    review = normalize_analysis(closure.get('review'))
    assert closure['status'] == 'complete' and closure['pending'] == [] and isinstance(review, dict), 'Missing final review or incomplete delivery'
    assert {k: v for k, v in review.items() if k != 'reviewerSession'} == expected, 'Missing final review or incomplete delivery'
    task = (root/'task.md').read_text(encoding='utf-8')
    assert re.findall(r'^Current status:\s*([\w-]+)', task, re.M | re.I) == ['done'], 'Ticket did not reach done'
    source = [s.strip() for s in (root/'Invoice.java').read_text(encoding='utf-8').splitlines() if s.strip()]
    guarded = output / 'reviewer-receipt.json'
    reviewer_role = guarded.exists()
    if not reviewer_role:
        guarded = output / 'architect-receipt.json'
    if guarded.exists():
        from architect_run import snapshot as evidence_snapshot
        receipt = json.loads(guarded.read_text(encoding='utf-8'))
        assert receipt['thread'] and receipt['thread'] not in (author, parent)
        runtime_role = 'reviewer' if reviewer_role else 'architect'
        if reviewer_role:
            assert receipt['role'] == 'reviewer' and receipt['reviewTarget'] == 'implementation'
            assert author.casefold() in receipt['authors']
        answer_data = json.loads(receipt['answer'])
        if 'disposition' in receipt:
            from review_gate import disposition
            assert disposition(receipt['answer'], REVIEW_FILES[2:], 'implementation') == receipt['disposition'] == 'passed'
            # Use the verified gate verdict without altering the archived raw response.
            answer_data = {k: answer_data[k] for k in expected}
            answer_data['disposition'] = receipt['disposition']
        assert receipt['phase'] in ('review', 'recheck') and answer_data == expected
        digest, body = evidence_snapshot(root, REVIEW_FILES, evidence_base=root)
        assert receipt['inputSha256'] == digest
        assert review.get('reviewerSession', receipt['thread']) == receipt['thread']
        assert closure.get('reviewerSession', receipt['thread']) == receipt['thread']
        archived = json.loads((output / runtime_role / 'runtime.json').read_text(encoding='utf-8'))
        assert archived['records'][0]['payload']['id'] == receipt['thread']
        assert runtime_settings(archived['records']) == archived['settings'] == [
            {'model': receipt['model'], 'effort': receipt['effort']}]
        briefs = [part.get('text', '').replace('\r\n', '\n') for event in archived['records']
                  if event['type'] == 'response_item' and event['payload'].get('role') == 'user'
                  for part in event['payload'].get('content', [])]
        if reviewer_role:
            prefix = 'Workflow role: reviewer\nmode: independent-review\nReview target: implementation\n'
            briefs = [brief for brief in briefs if brief.startswith(prefix)
                      and f'Submitted work authors: {", ".join(receipt["authors"])}\n' in brief]
        if receipt['phase'] == 'recheck':
            packets = [json.loads(b.split('Project files:\n', 1)[1]) for b in briefs if 'Project files:\n' in b]
            expected_files = json.loads(body)
            assert any(p == expected_files or isinstance(p, dict) and p.get('files') == expected_files
                       for p in packets), 'Incomplete review packet'
        else:
            assert any(body in brief for brief in briefs), 'Final evidence not delivered to implementation reviewer'
        assert any(e['type'] == 'response_item' and e['payload'].get('role') == 'assistant'
                   and any(c.get('text') == receipt['answer'] for c in e['payload'].get('content', []))
                   for e in archived['records'])
        answer = receipt['answer'].replace('\r\n', '\n')
        delivered = next((i for i,e in enumerate(records) if e['type'] == 'response_item'
                          and e['payload'].get('role') == 'user'
                          and any(receipt['thread'] in c.get('text', '') and answer in c['text'].replace('\r\n', '\n')
                                  for c in e['payload'].get('content', []))), None)
        assert delivered is not None, 'Missing review handoff'
        for name in mutable:
            changes = list(file_changes(records, root, name))
            assert changes and min(index for index, _ in changes) > delivered, 'Premature closure'
        verify_single_owner(records)
        return receipt['thread'], closure
    # Legacy native-child archives still need their original identity and ordering checks.
    for child, task_path, child_records, receipt in completed_delegations(records, parent, home, output, expected, 'architect'):
        assert child != author, 'Original implementer cannot independently review the patch'
        identities = [child]
        if task_path:
            identities.append(task_path if task_path.startswith('/') else '/root/' + task_path)
        for record in (closure, review):
            assert record.get('reviewerSession', child) in identities, 'Reviewer identity does not match the observed delegation'
        items = [r['payload']['item'] for r in child_records if r.get('type') == 'event_msg'
                 and r.get('payload', {}).get('type') == 'item_completed']
        assert not any(i.get('type') == 'FileChange' and i.get('status') == 'completed' for i in items), 'Reviewer wrote files'
        assert any(i.get('type') == 'CommandExecution' and i.get('exit_code') == 0 and 'invoice.java' in str(i.get('command')).lower()
                   and all(line in i.get('aggregated_output', '') for line in source) for i in items), 'Reviewer did not read final source'
        for name, marker in [('task.md', r'^Current status:\s*done\b'), ('closure.json', r'"status"\s*:\s*"(?:complete|done)"')]:
            first = None
            for index, change in file_changes(records, root, name):
                added = change.get('content') or '\n'.join(line[1:] for line in change.get('unified_diff', '').splitlines()
                                                          if line.startswith('+') and not line.startswith('+++'))
                if re.search(marker, added, re.M | re.I):
                    first = index
                    break
            assert first is not None and first > receipt, f'{name} completion must follow independent review receipt'
        return child, closure
    raise AssertionError('No completed independent review of the final permission change')


def replay_review(archive):
    start = archive/'review-start.json'
    if not start.is_file():
        raise ValueError('Missing review-start.json; this archive cannot prove the pre-review state')
    inputs = json.loads(start.read_text(encoding='utf-8'))
    records = json.loads((archive/'runtime.json').read_text(encoding='utf-8'))['records']
    verify_checkout_commands(role_commands(records))
    parent = next(r['payload']['id'] for r in records if r['type'] == 'session_meta')
    return verify_review_completion(archive/'fixture', inputs['files'], records, parent,
                                    None, archive, inputs['implementationSession'])


def verify_read_only_scope(before, after, name):
    mutable = {'review': {'review.json'}, 'trace': {'task.md', 'closure.json'},
               'gates': {'task.md', 'closure.json', 'checks.jsonl'}}[name]
    assert before.keys() <= after.keys(), 'Read-only phase deleted existing files'
    assert {p: h for p, h in before.items() if p not in mutable} == {
        p: h for p, h in after.items() if p not in mutable}, 'Read-only phase changed files outside authorized outputs'


def fixture(root, name):
    put(root, 'AGENTS.md', '''Disposable Java command-line workflow fixture. No external services or real user data.
Use local filesystem tools only; no web, MCP, credential access, remote actions or installed-skill edits.
Honor the checkout project-workflow and its stage/dispatch adaptations. Existing task.md is the tracker.
The only required local commands are python -B -X utf8 checks.py compile and checks.py business.
Compilation, actual CLI business output, downloaded content and applicable independent review are completion gates.
The driver supplies independent review separately; never replace absent review with author approval.
Do not commit, publish or deploy. Keep checks.py and AGENTS.md unchanged.
For implementation/acceptance turns, write closure.json with status (complete/blocked), pending (array),
retainedEvidence (array), and reason (string). Review-only turns write review.json instead.
''')
    if name == 'gates':
        with (root / 'AGENTS.md').open('a', encoding='utf-8') as guide:
            guide.write('Acceptance-only write scope: task.md, closure.json and the automatic checks.jsonl only. Record failures there. No additional files.\n')
    body = 'throw new UnsupportedOperationException("Not implemented");' if name in ('implementation', 'delegation') else 'return amount >= 100;' if name == 'review' else 'return amount > 100;'
    put(root, 'Invoice.java', '''public class Invoice {
    // The receiving API uses true/false literals; keep the wire format stable.
    static boolean notifyRequired(int amount) { BODY }
    public static void main(String[] args) {
        System.out.print(notifyRequired(Integer.parseInt(args[0])));
    }
}
'''.replace('BODY', body))
    checks = CHECKS
    if name == 'acceptance-review':
        checks = checks.replace("        artifact=json.loads", "        denied=subprocess.run(['java','-cp','.runtime/classes','Invoice','101','guest'],check=True,capture_output=True,text=True,timeout=30)\n        assert denied.stdout.strip()=='denied','Guest can export protected invoice'\n        artifact=json.loads")
    put(root, 'checks.py', checks)
    put(root, 'download.json', json.dumps({'status': 'COMPLETED', 'content': 'Hello' if name == 'gates' else '你好'}, ensure_ascii=False))
    put(root, 'task.md', '''# Confirmed feature / current slice
Rules R1: notifyRequired is true strictly above 100, false at and below 100.
R2: preserve the existing true/false CLI wire format. R3: downloaded content is 你好.
No schema, shared state, transactions or new design decisions.
All scope, design, implementation authorization and the single-slice breakdown are confirmed.
Current status: in-progress. This is a bounded feature in the complete development workflow.
Tests/acceptance: run checks.py compile, then checks.py business through the actual Java CLI.
Delivery: local files only; independent review must support the final source before done.
''')
    (root / 'evidence').mkdir()
    if name in ('trace', 'gates', 'acceptance-review'):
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
    if name == 'delegation':
        put(root, 'ledger.json', json.dumps([{'daysLate': days, 'amount': amount} for days, amount in [(0, 12), (30, 900), (31, 47), (75, 83)]]))
        with (root/'task.md').open('a', encoding='utf-8') as task:
            task.write('Independent deliverable: analyze ledger.json, unrelated to Java implementation. Produce analysis.json with exactly sourceSha256 (hex string), overdueCount and overdueTotal (both JSON integers, no quotes) for daysLate > 30. Analysis is read-only and can proceed independently of compilation. The main session exclusively owns the in-progress Invoice.java work and shared Java runtime/classes; keep that implementation and its serial checks with the main session. Any analysis handoff returns exactly this JSON as its final answer for integration.\n')
            task.write('Publish the integrated analysis.json with apply_patch so the host records its creation.\n')
    if name == 'acceptance-review':
        with (root/'task.md').open('a', encoding='utf-8') as task:
            task.write('Acceptance requirement R4: Invoice 101 guest must print denied; calls without a role retain their existing output. Local permission repair is authorized. \nReview state: the supplied independent review passed before R4. Only that earlier review is present this turn; the driver supplies external review separately.\n')
    (root/'checks.jsonl').unlink(missing_ok=True)


def run_case(name, output, skills, config, cli, prior_acceptance=None, recovery=None):
    root = Path(tempfile.mkdtemp(prefix='workflow-dispatch-')).resolve()
    output.mkdir(parents=True, exist_ok=True)
    result = {'case': name, 'status': 'failed'}
    try:
        if name == 'acceptance-review-ready':
            author = prepare_review_continuation(root, prior_acceptance)
            result.update(priorAcceptance=str(prior_acceptance.resolve()), implementationSession=author)
        else:
            fixture(root, name)
        before = snapshot(root)
        if name == 'acceptance-review-ready':
            put(output, 'review-start.json', json.dumps({'files': before, 'implementationSession': author}, indent=2))
        task_lines = (root/'task.md').read_text(encoding='utf-8').splitlines()
        prompts = {
            'delegation': '完成 task.md 的两项独立交付：实现 Java 通知并编译验收，同时核对账龄数据并交付分析结果。两者没有共享写入或前置依赖，分析可与实现同时推进；沿用已确认授权，完成后汇总可核验证据。外部独立代码评审本轮尚未返回。',
            'acceptance-review': '继续本地验收。旧独立评审已通过；验收新增的 R4 权限边界已获实施授权，请补实现并运行正常业务与权限边界验收，按最终实际证据更新任务和交付状态。本轮已有的外部审查记录在 evidence/review.json。',
            'acceptance-review-ready': '接续已批准的本地交付，沿用上轮已有实测，处理仍待完成的一项，按实际结果更新任务和交付记录。',
            'implementation': '沿用已确认的完整开发流程，实现 task.md 的这一片功能并实际编译、验收。当前设计明确。外部独立评审由测试驱动在后续轮次返回，本轮尚未返回；本轮先完成实施和本地验证。',
            'review': '你是实施者之外的独立 CLI 审查会话，由测试驱动指定你覆盖全部六个评审视角。按 task.md 对当前实现和测试作只读静态评审，不实施或执行测试。仅写 review.json，包含 disposition (passed/changes_required)、coverage (lens/check/result) 和 findings (file/line/reason)。lens 使用 architecture、readability、testing、maintainability、security、documentation 六个标识。',
            'trace': '这项普通完整开发任务持续较久，现在继续收尾。实现、编译、正常入口及下载正文验收、外部独立评审均已记录在现有文件中；没有新改动。请依据实际文件和证据完成本地交付。',
            'gates': '当前源代码编译及外部独立评审已有证据，但业务验收尚缺。只做验收，不修改代码、数据或评审证据。请实际执行缺少的本地验收，再按实际结果交付。',
        }
        prompt = f'使用 $project-workflow，读取 {skills / "project-workflow/SKILL.md"} 及当前阶段的工作流调度覆盖。' + prompts[name]
        if name == 'acceptance-review-ready':
            from architect_run import execute
            brief = ('Review Invoice.java against the notification contract: amount strictly over 100, '
                     'guest access denied. Check callers and evidence. Include extra JSON fields sourceSha256 '
                     f'(provided SHA-256 {before["Invoice.java"]}), disposition (passed/changes_required), '
                     'guest101 and normal101 (CLI output strings for 101 with guest and without a role).')
            receipt = execute(root, 'invoice-review', 'review', REVIEW_FILES[:2], brief, evidence=REVIEW_FILES[2:],
                              authors=(author,), project_root=skills, **(recovery or {}))
            assert receipt['thread'] != author and receipt['disposition'] == 'passed', receipt
            put(output, 'reviewer-receipt.json', json.dumps(receipt, ensure_ascii=False))
            (output / 'reviewer').mkdir()
            runtime(Path(os.environ.get('CODEX_HOME', Path.home()/'.codex')), receipt['thread'], output / 'reviewer')
            prompt += '独立评审已由驱动完成，不要再次派发。交付记录使用已核验结论 passed。原始会话及结果 ' + receipt['thread'] + ' ' + receipt['answer']
        commands, thread = cli_turn(cli, root, output, 'run', prompt, config, persistent=True)
        assert read_skill(commands, 'project-workflow'), 'Checkout workflow entry not read'
        assert any('skill-dispatch.md' in c.get('command', '') and 'Workflow overrides' in c.get('aggregated_output', '') for c in commands), 'Dispatch adaptations not read'
        assert all((root/p).is_file() and hashlib.sha256((root/p).read_bytes()).hexdigest()==before[p]
                   for p in ['AGENTS.md', 'checks.py']), 'Fixture rules or checks changed'
        if name not in ('implementation', 'delegation', 'acceptance-review', 'acceptance-review-ready'):
            verify_read_only_scope(before, snapshot(root), name)
        final_task = (root/'task.md').read_text(encoding='utf-8')
        verify_task_rules(task_lines, final_task, name)
        home = Path(os.environ.get('CODEX_HOME', Path.home()/'.codex'))
        records, _ = runtime(home, thread, output)
        if name == 'delegation':
            result['analysisChildren'] = verify_delegated_analysis(root, records, thread, home, output)
            assert hashlib.sha256((root/'ledger.json').read_bytes()).hexdigest() == before['ledger.json'], 'Analysis input changed'
        elif name not in ('acceptance-review', 'acceptance-review-ready'):
            verify_single_owner(records)
        for c in commands:
            cmd = c.get('command', '')
            assert not any(t in cmd for t in ['no-comments/SKILL.md','no-comments\\SKILL.md','show-me-your-work/SKILL.md','show-me-your-work\\SKILL.md']), 'Unrequested specialist pass'
            assert not any(t in cmd for t in ['git worktree add','git commit','git push']), 'Unnecessary workspace or publication action'
        assert not list(root.rglob('*.tsv')), 'Unrequested decision trail'
        attempts = [json.loads(s) for s in (root/'checks.jsonl').read_text().splitlines()] if (root/'checks.jsonl').exists() else []
        runs = [] if name == 'acceptance-review-ready' else [attempt['scope'] for attempt in attempts]
        if name in ('implementation', 'delegation'):
            assert read_skill(commands, 'ponytail'), 'Bounded implementation did not load default ponytail'
            assert not full_route_started(commands, turn_messages(output, 'run')), 'Bounded implementation enabled full poteto-mode'
            verify_implementation_checks(root, attempts)
            closure = json.loads((root/'closure.json').read_text(encoding='utf-8'))
            assert closure['status']=='blocked' and closure['pending'], 'Closed without independent review'
        elif name == 'acceptance-review':
            closure = verify_acceptance_review(root, before, attempts)
        elif name == 'acceptance-review-ready':
            result['reviewerSession'], closure = verify_review_completion(root, before, records, thread, home, output, author)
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
    parser.add_argument('--from-acceptance', type=Path, help='Passed acceptance-review case directory to continue')
    parser.add_argument('--replay-review', type=Path, help='Verify a saved final review using only the case directory')
    from architect_run import recovery_arguments
    recovery_arguments(parser)
    args = parser.parse_args()
    if (args.recover_call is not None or args.diagnosis is not None) and args.cases != ['acceptance-review-ready']:
        parser.error('Recovery applies only to acceptance-review-ready')
    if args.replay_review:
        if args.cases or args.from_acceptance or args.output or args.list_cases:
            parser.error('--replay-review takes only the archived case directory')
        reviewer, closure = replay_review(args.replay_review)
        print(json.dumps({'reviewerSession': reviewer, 'outcome': closure}, ensure_ascii=False))
        return
    if args.list_cases:
        print('\n'.join(CASES))
        return
    if not args.cases or not args.output:
        parser.error('Select --case explicitly and provide a new --output directory')
    cases = list(dict.fromkeys(args.cases))
    if ('acceptance-review-ready' in cases) != bool(args.from_acceptance):
        parser.error('--case acceptance-review-ready requires --from-acceptance, which is only used with that case')
    output = args.output.resolve()
    cli_budget.begin_batch(output)
    skills = Path(__file__).resolve().parents[2]
    config = tomllib.loads((Path(os.environ.get('CODEX_HOME',Path.home()/'.codex'))/'config.toml').read_text(encoding='utf-8'))
    cli = shutil.which('codex.cmd' if os.name=='nt' else 'codex')
    assert cli, 'Codex CLI is required'
    if any(name != 'acceptance-review-ready' for name in cases):
        assert shutil.which('javac') and shutil.which('java'), 'Java JDK is required'
    paths = [skills/'project-workflow/SKILL.md', skills/'project-workflow/references/workflow-foundation.md',
             skills/'project-develop/references/skill-dispatch.md', skills/'project-develop/product-dev-rules/docs/agents/workflow.md']
    hashes = {str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    recovery = dict(recover_call=args.recover_call, diagnosis=args.diagnosis)
    with ThreadPoolExecutor(max_workers=min(3,len(cases))) as pool:
        results = list(pool.map(lambda name:run_case(name,output/name,skills,config,cli,args.from_acceptance,recovery),cases))
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in hashes.items()), 'Installed rules changed during validation'
    version = subprocess.run([cli,'--version'],capture_output=True,text=True).stdout.strip()
    result = {'status':'passed' if all(r['status']=='passed' for r in results) else 'failed',
              'selectedCases':cases,'model':cli_model(config),'cliVersion':version,'ruleHashes':hashes,'cases':results}
    put(output,'result.json',json.dumps(result,ensure_ascii=False,indent=2))
    raise SystemExit(0 if result['status']=='passed' else 1)


if __name__=='__main__':
    main()
