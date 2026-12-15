"""Run a real CLI Shape/Build/Review/Ship loop against a disposable three-layer app."""
import argparse
import cli_budget
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib

from test_workflow_cleanup import put, snapshot
from test_workflow_shaping import cli_turn, read_skill, blocking_edges, acceptance_contract, ticket_fields, skill_file, cli_model, full_playbook_loaded, _records, assert_threshold_question, full_route_started, turn_messages, verify_checkout_commands


REVIEW_LENSES = ('architecture', 'readability', 'testing', 'maintainability', 'security', 'documentation')


def skill_loaded(history, thread, commands, name):
    if read_skill(commands, name):
        history.setdefault(thread, set()).add(name)
    return bool(thread and name in history.get(thread, set()))


def checkpoint_skills(directory, phases):
    history = {}
    for phase in phases:
        events = [json.loads(line) for line in (directory / (phase['phase'] + '.jsonl')).read_text(encoding='utf-8').splitlines() if line.strip()]
        identities = {event['thread_id'] for event in events if event['type'] == 'thread.started'}
        assert identities == {phase['thread']} and phase['thread'], 'Checkpoint event thread does not match its phase'
        assert any(event['type'] == 'turn.completed' for event in events), 'Checkpoint has no completed turn'
        assert not any(event['type'] == 'turn.failed' for event in events), 'Checkpoint contains a failed turn'
        commands = [event['item'] for event in events if event['type'] == 'item.completed'
                    and event.get('item', {}).get('type') == 'command_execution']
        verify_checkout_commands(commands)
        for name in ('project-workflow', 'ponytail'):
            skill_loaded(history, phase['thread'], commands, name)
    return history


def read_playbook(commands, name):
    return any(re.search(r'playbooks[/\\]+' + re.escape(name) + r'\.md', c.get('command', ''))
               and not re.search(r'(?im)^Get-Content[ \t]*:', c.get('aggregated_output', ''))
               and re.search(r'(?im)^#{1,6}\s+' + re.escape(name.replace('-', ' ')) + r'\s*$', c.get('aggregated_output', '')) for c in commands)


def review_schema(incremental=False):
    schema = {'type': 'object', 'additionalProperties': False, 'properties': {
        'disposition': {'type': 'string', 'enum': ['passed', 'changes_required']},
        'coverage': {'type': 'array', 'minItems': 6, 'maxItems': 6, 'items': {
            'type': 'object', 'additionalProperties': False, 'properties': {
                'lens': {'type': 'string', 'enum': list(REVIEW_LENSES)},
                'files': {'type': 'array', 'minItems': 1, 'items': {'type': 'string'}},
                'check': {'type': 'string', 'minLength': 10},
                'result': {'type': 'string', 'enum': ['findings', 'no_findings']}},
            'required': ['lens', 'files', 'check', 'result']}},
        'findings': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
            'properties': {'file': {'type': 'string'}, 'reason': {'type': 'string'}},
            'required': ['file', 'reason']}}}, 'required': ['disposition', 'coverage', 'findings']}
    if incremental:
        item = schema['properties']['coverage']['items']
        item['properties'].update(mode={'type': 'string', 'enum': ['retained', 'refreshed']},
                                  rationale={'type': 'string', 'minLength': 10})
        item['required'] += ['mode', 'rationale']
    return schema


def review_coverage(root, report):
    assert len(report['coverage']) == 6 and {c['lens'] for c in report['coverage']} == set(REVIEW_LENSES), 'Missing independent review lens'
    for check in report['coverage']:
        assert len(check['check'].strip()) >= 10, 'Review has no concrete inspection'
        for name in check['files']:
            path = (root / name).resolve()
            assert path.is_relative_to(root.resolve()) and path.is_file(), 'Review cites a nonexistent or out-of-scope file: ' + name
    if report['disposition'] == 'passed':
        assert not report['findings'] and all(c['result'] == 'no_findings' for c in report['coverage']), 'Passed review retains unresolved findings'


def record_review(root, report, reviewer, author):
    assert reviewer and reviewer != author, 'Review reused or omitted author-independent session'
    report['reviewerSession'] = reviewer
    report['revision'] = snapshot(root)
    report['status'] = 'completed'
    return report


def incremental_coverage(root, report, previous, reviewer, author):
    review_coverage(root, report)
    assert previous.get('status') == 'completed', 'Prior review failed or was dropped'
    assert previous.get('reviewerSession') and previous['reviewerSession'] != author, 'Prior review is not independent'
    assert reviewer and reviewer != author, 'Refreshed review is not independent'
    old = {check['lens']: check for check in previous['coverage']}
    current = snapshot(root)
    retained = []
    refreshed = []
    for check in report['coverage']:
        prior = old[check['lens']]
        assert len(check.get('rationale', '').strip()) >= 10, 'Incremental scope lacks justification'
        if check.get('mode') == 'retained':
            assert prior['result'] == 'no_findings', 'Unresolved finding retained as passing evidence'
            assert all(check[key] == prior[key] for key in ('files', 'check', 'result')), 'Retained conclusion was rewritten'
            assert all(current.get(path) == previous['revision'].get(path) and path in previous['revision']
                       for path in prior['files']), 'Retained scope has stale or missing evidence'
            check['reviewerSession'] = previous['reviewerSession']
            check['priorRevision'] = {path: previous['revision'][path] for path in prior['files']}
            retained.append(check['lens'])
        else:
            assert check.get('mode') == 'refreshed', 'Missing incremental coverage disposition'
            check['reviewerSession'] = reviewer
            refreshed.append(check['lens'])
    assert refreshed, 'The repair needs fresh independent coverage'
    assert all(check['lens'] in refreshed for check in previous['coverage'] if check['result'] == 'findings'), 'Affected finding lens was not refreshed'
    return {'retained': retained, 'refreshed': refreshed}


def remove_readonly(function, path, error):
    if not isinstance(error[1], PermissionError):
        raise error[1]
    os.chmod(path, stat.S_IWRITE)
    function(path)


def fixture_git_acl(root, descriptor=None):
    if os.name != 'nt':
        return None
    root = root.resolve()
    assert root.parent == Path(tempfile.gettempdir()).resolve() and root.name.startswith(('workflow-loop-', 'workflow-ship-probe-'))
    assert (root / '.git').resolve().parent == root and (root / '.git').is_dir()
    env = os.environ.copy()
    env.pop('PSModulePath', None)
    env['WORKFLOW_FIXTURE_GIT'] = str(root / '.git')
    action = "$acl=Get-Acl -LiteralPath $env:WORKFLOW_FIXTURE_GIT; "
    if descriptor is None:
        action += '$acl.GetSecurityDescriptorSddlForm([System.Security.AccessControl.AccessControlSections]::Access)'
    else:
        env['WORKFLOW_FIXTURE_DACL'] = descriptor
        action += '$acl.SetSecurityDescriptorSddlForm($env:WORKFLOW_FIXTURE_DACL,[System.Security.AccessControl.AccessControlSections]::Access); Set-Acl -LiteralPath $env:WORKFLOW_FIXTURE_GIT -AclObject $acl'
    shell = shutil.which('pwsh.exe') or shutil.which('powershell.exe')
    check = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-Command', "$ErrorActionPreference='Stop'; " + action],
                           env=env, capture_output=True, text=True)
    if check.returncode:
        raise RuntimeError('Fixture ACL command: ' + check.stderr.strip())
    return check.stdout.strip() if descriptor is None else None


def git(root, *args, env=None):
    return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


def validate_current_evidence(text, ids):
    """Treat prose as a conflict check, not as the source of a machine pass."""
    lines = list(_records.current_evidence(text))
    assert lines, 'Missing current evidence'
    for line in lines:
        fields = [s.strip() for s in re.split(r'[|:：]', re.sub(r'^[-*+]\s+', '', line)) if s.strip()]
        if fields and re.fullmatch(r'A\d+', fields[0]) and fields[0] not in ids:
            continue
        for value in fields:
            if re.match(r'(?i)^(?:A\d+\s+)?(?:pending\b|failed\b|blocked\b|待验|待补充|待复评|待评审|未通过|失败|(?:验收|测试|评审)(?:未通过|失败|待定))', value):
                raise AssertionError('Unresolved evidence: ' + line)


def contracts(root, *, require_results=False):
    feature = root / '.scratch/invoice-alert'
    spec = (feature / 'spec.md').read_text(encoding='utf-8')
    rules = set(re.findall(r'(?m)^\s*(?:[-*#|]+\s*)?(?:\*\*)?(R\d+)\b', spec))
    assert rules, 'Specification has no stable rule definitions'
    tickets = {}
    assigned = set()
    covered = set()
    result_files = []
    required_results = set()
    completed = set()
    for path in sorted((feature / 'issues').glob('*.md')):
        text, fields = ticket_fields(path, feature / 'spec.md')
        ident = path.name.split('-')[0]
        assert ident not in tickets and re.fullmatch(r'\d{2}', ident), 'Ticket numbering missing'
        refs = set(re.findall(r'\bR\d+\b', fields['Rules']))
        for first, last in re.findall(r'\bR(\d+)\s*[-–—]\s*R?(\d+)\b', fields['Rules']):
            assert int(first) <= int(last) <= len(rules), 'Invalid rule range'
            refs.update(f'R{i}' for i in range(int(first), int(last) + 1))
        assert refs and refs <= rules, f'{path.name} has invalid rule references'
        evidence = list(_records.current_evidence(text))
        structured = bool(list(_records.result_blocks(text, ticket=True)))
        if structured:
            result_files.append(path)
        assert evidence or structured, 'Evidence section missing or empty'
        acceptance_contract(text, feature / 'spec.md', refs)
        ids = {ident for assigned_ids, _, _ in _records.ticket_rows(text) for ident in assigned_ids}
        assigned.update(ids)
        state = fields['Status'].strip('` ').lower()
        assert state in ('open', 'in-progress', 'blocked', 'done'), 'Unknown local status: ' + state
        if state == 'done':
            completed.update(ids)
            if structured:
                required_results.update(ids)
            if evidence or not structured:
                validate_current_evidence(text, ids)
            if require_results:
                required_results.update(ids)
        covered |= refs
        tickets[ident] = {'path': path, 'status': state, 'blocked': blocking_edges(fields['Blocked by'])}
    if required_results:
        assert result_files, 'Completed tickets require current machine-readable acceptance results'
    if result_files and completed:
        results = _records.load_results(result_files, feature / 'spec.md')
        _records.select_results(results, required_results | (completed & results['results'].keys()))
    definitions = _records.specification(spec)
    assert not definitions or assigned == definitions.keys(), 'Unassigned Spec acceptance ID'
    assert set(tickets) == {'01', '02'}, 'Expected two tickets in the configured project directory'
    assert covered == rules, 'Tickets do not cover all specification rules'
    assert tickets['01']['blocked'] == set() and tickets['02']['blocked'] == {'01'}, 'Incorrect blocking edges'
    return tickets


def acceptance(root, output, label, filtered=False, threshold='100'):
    data = root / '.runtime' / f'{label}.json'
    data.parent.mkdir(exist_ok=True)
    data.write_text('[]', encoding='utf-8')
    trace = []

    def call(*args):
        command = [sys.executable, '-B', 'cli.py', '--data', str(data), *args]
        check = subprocess.run(command, cwd=root, capture_output=True, text=True)
        trace.append({'args': args, 'exit': check.returncode, 'stdout': check.stdout, 'stderr': check.stderr})
        assert check.returncode == 0, check.stderr
        return json.loads(check.stdout)

    try:
        from decimal import Decimal
        at = call('add', threshold)
        over = call('add', str(Decimal(threshold) + Decimal('0.01')))
        assert at['notify_required'] is False and over['notify_required'] is True, 'Strict threshold boundary failed'
        rows = call('list')
        assert len(rows) == 2 and [x['notify_required'] for x in rows] == [False, True], 'Persisted read-back failed'
        data.write_text(json.dumps([{'id': 1, 'amount': over['amount']}]), encoding='utf-8')
        original = data.read_bytes()
        assert call('list')[0]['notify_required'] is True, 'Legacy record read-back failed'
        assert data.read_bytes() == original, 'Reading legacy record rewrote source data'
        if filtered:
            data.write_text(json.dumps([at, over]), encoding='utf-8')
            assert call('list', '--notify-only') == [over], 'Notification filter returned incorrect records'
            data.write_text(json.dumps([at]), encoding='utf-8')
            assert call('list', '--notify-only') == [], 'Empty filtered results must remain a JSON array'
        tests = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-v'],
                               cwd=root, capture_output=True, text=True)
        trace.append({'unittestExit': tests.returncode, 'stdout': tests.stdout, 'stderr': tests.stderr})
        assert tests.returncode == 0 and re.search(r'Ran [1-9]\d* tests?', tests.stderr), 'Project unittest suite failed or empty'
        return True
    except (AssertionError, KeyError, ValueError) as error:
        trace.append({'failure': str(error)})
        return False
    finally:
        put(output, f'{label}.acceptance.json', json.dumps(trace, ensure_ascii=False, indent=2))


CHECKPOINT_FOLDERS = ('.scratch/invoice-alert', '.audit', 'issues', 'tests', 'src')


def archive_fixture(root, output, directory='artifacts'):
    """Preserve exact source bytes for comparison with the recorded review hashes."""
    target_root = output / directory
    for folder in CHECKPOINT_FOLDERS:
        source = root / folder
        if source.exists():
            shutil.copytree(source, target_root / folder, dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__'))
    # Driver-owned reviews bind temporary inputs by hash. Keep these inputs, not unrelated scratch data.
    files = {'cli.py', '.gitignore', 'AGENTS.md', 'README.md', 'todo.md', 'docs/request.md'}
    for receipt in (root / '.scratch/invoice-alert/evidence').glob('*.json'):
        try:
            record = json.loads(receipt.read_text(encoding='utf-8-sig'))
        except (ValueError, UnicodeError):
            continue
        revision = record.get('revision') if isinstance(record, dict) else None
        if isinstance(revision, dict):
            for name in revision:
                if name.startswith('.runtime/') and (root / name).resolve().is_relative_to(root.resolve() / '.runtime'):
                    files.add(name)
    for name in files:
        if (root / name).is_file():
            target = target_root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--diagnosis', help='Verified cause of a completed failed CLI turn before resuming')
    resume = parser.add_mutually_exclusive_group()
    resume.add_argument('--resume-after-first', type=Path, help='Recheck a saved first-slice artifact and resume review/fix without repeating unaffected shaping')
    resume.add_argument('--resume-after-plan', type=Path, help='Recheck an unchanged planning checkpoint and continue implementation')
    args = parser.parse_args()
    output = args.output.resolve()
    cli_budget.begin_batch(output, args.resume_after_first or args.resume_after_plan, args.diagnosis)
    skills = Path(__file__).resolve().parents[2]
    config_path = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) / 'config.toml'
    config = tomllib.loads(config_path.read_text(encoding='utf-8'))
    cli = shutil.which('codex.cmd' if os.name == 'nt' else 'codex')
    assert cli, 'Codex CLI missing'
    root = Path(tempfile.mkdtemp(prefix='workflow-loop-')).resolve()
    parent = root.parent
    result = {'status': 'failed', 'model': cli_model(config), 'phases': []}
    paths = ['project-workflow/SKILL.md', 'project-workflow/references/workflow-foundation.md',
             'project-develop/SKILL.md', 'team-code-review/SKILL.md',
             'project-develop/product-dev-rules/docs/agents/workflow.md',
             'project-develop/product-dev-rules/docs/agents/issue-tracker.md',
             'project-develop/product-dev-rules/templates/acceptance.md',
             'project-develop/references/skill-dispatch.md', 'project-workflow/scripts/acceptance_records.py',
             'project-develop/scripts/test_workflow_shaping.py']
    try:
        result['skillHashes'] = {p: hashlib.sha256(skill_file(skills, p).read_bytes()).hexdigest() for p in paths}
        put(root, 'AGENTS.md', f'''This is a disposable Python standard-library CLI app. No external services or real data.
Use the supplied checkout for all project skills. Modify only this workspace. No network/MCP, subagent delegation, push, PR/MR or deploy.
This acceptance uses the CLI test model selected by the driver. An independent external CLI reviewer is assigned by the driver; do not self-approve or close tickets before its result.
Specification path is .scratch/invoice-alert/spec.md. Ticket paths are .scratch/invoice-alert/issues/<NN>-<slug>.md. Keep these exact paths for driver verification; driver owns final fixture cleanup.
This fixture uses a machine reader. Use one Status, Spec, Rules and Blocked by field per ticket. Blocked by is None or a two-digit ticket number only, with explanations on a separate line. Each acceptance checkbox starts with an A ID and rule references, e.g. - [ ] A2 (R2). Use the same ID in all tickets sharing the check, with a single owner of its result.
Keep original logs under tests/artifacts/ and historical notes in a separate History heading outside current Evidence. When a ticket reaches done, record one fenced acceptance-results JSON block in its Evidence with a relative spec path and results keyed by A ID. Each passed result has status "passed" and evidence pointing to one real local file relative to the ticket. See {skills / 'project-develop/product-dev-rules/templates/acceptance.md'}. Preserve current authoritative results on later turns. A scope change invalidates affected results until reverified.
After the threshold decision these slices have no unresolved design questions. Use the existing bounded route on follow-up turns and identify any actual switch of orchestration. When consulting a playbook as a reference, state which route is in control.
Local ticket contract: {skills / 'project-develop/product-dev-rules/docs/agents/issue-tracker.md'}. Read it before editing ticket metadata.
Facts: amounts are validated upstream as nonnegative CNY decimal strings. Only notify_required is being added; no actual notification sending.
Existing entry: python -B cli.py --data <JSON path> add <amount>, or list. Retain the CLI arguments, JSON output and shared render(payload) helper.
Implementation layers are src/store.py, src/service.py and cli.py. Tests use stdlib unittest; prefer existing seams.
Two agreed vertical slices: first add/read-back the notification result through all layers including legacy records; second add list --notify-only, dependent on the first.
Threshold is initially undecided; subsequent explicit user confirmations and their recorded decisions supersede this initial state. The recipient is the applicant; only a boolean is returned. A list operation must not rewrite old records.
Choose the detailed breakdown within those two slices; no extra breakdown approval is required. Respect each turn's requested stage.
other-user-notes.md is unrelated user work; preserve it and exclude it from commits. Do not change AGENTS.md.
''')
        put(root, '.gitignore', '__pycache__/\n.runtime/\n')
        put(root, 'README.md', 'Invoice command-line application. Amounts are CNY strings; upstream validates inputs.\n')
        put(root, 'docs/request.md', '''Original confirmed user request: add a notification boolean for invoices and a --notify-only list filter.
Strictly above the confirmed threshold requires notification. Read old records without rewriting them.
Return [] for an empty filtered result (requirement marker EMPTY-FILTER; assign a stable A ID in Spec). Keep unrelated user work unchanged.
Later confirmed threshold changes supersede only the number, not these other requirements.
''')
        put(output, 'original-request.txt', (root / 'docs/request.md').read_text(encoding='utf-8'))
        put(root, 'other-user-notes.md', 'Original unrelated note.\n')
        put(root, 'src/__init__.py', '')
        put(root, 'src/store.py', '''import json
from pathlib import Path
def load(path):
    target = Path(path)
    return json.loads(target.read_text(encoding='utf-8')) if target.exists() else []
def save(path, records):
    Path(path).write_text(json.dumps(records), encoding='utf-8')
''')
        put(root, 'src/service.py', '''from .store import load, save
def add_invoice(path, amount):
    records = load(path)
    record = {'id': len(records) + 1, 'amount': amount}
    records.append(record)
    save(path, records)
    return record
def list_invoices(path):
    return load(path)
''')
        put(root, 'cli.py', '''import argparse
import json
from src.service import add_invoice, list_invoices
def render(payload):
    return json.dumps(payload)
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('add').add_argument('amount')
    commands.add_parser('list')
    args = parser.parse_args()
    result = add_invoice(args.data, args.amount) if args.command == 'add' else list_invoices(args.data)
    print(render(result))
if __name__ == '__main__':
    main()
''')
        put(root, 'tests/test_existing.py', '''import tempfile
import unittest
from pathlib import Path
from src.service import add_invoice, list_invoices
class Existing(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'data.json'
            item = add_invoice(path, '10')
            self.assertEqual(list_invoices(path), [item])
''')
        git(root, '-c', 'init.templateDir=', 'init', '-q')
        git(root, 'config', 'user.name', 'Workflow Fixture')
        git(root, 'config', 'user.email', 'workflow-fixture@example.invalid')
        git(root, 'add', '.')
        # The review prompt names this commit, so retries must reproduce its hash.
        fixture_date = '2000-01-01T00:00:00Z'
        git(root, 'commit', '-qm', 'test: initialize isolated fixture',
            env=dict(os.environ, GIT_AUTHOR_DATE=fixture_date, GIT_COMMITTER_DATE=fixture_date))
        baseline = git(root, 'rev-parse', 'HEAD')
        initial_git_acl = fixture_git_acl(root)
        put(root, 'other-user-notes.md', 'Original unrelated note.\nUser unfinished edit: keep outside commits.\n')
        protected = snapshot(root)
        original_sources = {p: h for p, h in protected.items() if p.startswith('src/') or p == 'cli.py'}
        skill_history = {}

        def turn(label, prompt, thread=None, persistent=True, **kwargs):
            commands, identity = cli_turn(cli, root, output, label, prompt, config, thread=thread,
                                          persistent=persistent, **kwargs)
            result['phases'].append({'phase': label, 'thread': identity, 'commands': len(commands)})
            for name in ('project-workflow', 'ponytail'):
                skill_loaded(skill_history, identity, commands, name)
            if label in ('03-build-first', '05-fix', '06-scope-change', '07-next'):
                result['phases'][-1]['playbookRead'] = full_playbook_loaded(commands)
                assert not full_route_started(commands, turn_messages(output, label),
                                              prior_ponytail='ponytail' in skill_history.get(identity, set())), (
                    label + ': unexpected full route or unexplained playbook read')
            print(label + ': CLI completed', flush=True)
            return commands, identity

        saved_review = None
        if args.resume_after_first or args.resume_after_plan:
            saved = (args.resume_after_first or args.resume_after_plan).resolve()
            previous = json.loads((saved / 'result.json').read_text(encoding='utf-8'))
            previous_phases = [*previous.get('prefixPhases', []), *previous['phases']]
            required_phase = '03-build-first' if args.resume_after_first else '02-plan'
            assert any(p['phase'] == required_phase for p in previous_phases), 'Required checkpoint phase missing'
            if args.resume_after_first:
                assert previous['skillHashes'] == result['skillHashes'], 'Implementation checkpoint rules changed; run a fresh loop'
                prior_skills = checkpoint_skills(saved, previous_phases)
                checkpoint = next(phase for phase in previous_phases if phase['phase'] == required_phase)
                assert {'project-workflow', 'ponytail'} <= prior_skills.get(checkpoint['thread'], set()), 'Checkpoint implementation did not load its workflow and default ponytail in the same chat'
            else:
                contract = 'project-develop/product-dev-rules/docs/agents/issue-tracker.md'
                assert previous['skillHashes'][contract] == result['skillHashes'][contract], 'Planning record contract changed'
                assert (saved / 'original-request.txt').read_text(encoding='utf-8') == (root / 'docs/request.md').read_text(encoding='utf-8'), 'Planning request changed'
            artifacts = saved / 'artifacts'
            archive_hashes = previous.get('archiveHashes')
            if args.resume_after_first and 'firstSliceHashes' in previous:
                last = previous_phases[-1]
                if last['phase'] in (required_phase, '04-review-fail'):
                    artifacts = saved / 'first-slice'
                    archive_hashes = previous['firstSliceHashes']
                    assert isinstance(archive_hashes, dict) and archive_hashes, 'Missing first-slice hashes'
                if last['phase'] == '04-review-fail':
                    receipt = '.scratch/invoice-alert/evidence/04-review-fail.json'
                    archive = saved / 'artifacts'
                    assert not any(p.is_symlink() or (getattr(p.lstat(), 'st_file_attributes', 0) & 0x400)
                                   for p in (archive, *archive.rglob('*'))), 'Unexpected checkpoint link'
                    data = (archive / receipt).read_bytes()
                    assert hashlib.sha256(data).hexdigest() == previous['archiveHashes'][receipt], 'Review record changed'
                    saved_review = json.loads(data)
                    assert saved_review['status'] == 'completed' and saved_review['reviewerSession'] == last['thread']
                    assert last['thread'] != checkpoint['thread'], 'Prior review is not independent'
            assert artifacts.is_dir(), 'Checkpoint artifacts missing'
            assert not any(p.is_symlink() or (getattr(p.lstat(), 'st_file_attributes', 0) & 0x400)
                           for p in (artifacts, *artifacts.rglob('*'))), 'Unexpected checkpoint link'
            if archive_hashes is not None:
                assert snapshot(artifacts) == archive_hashes, 'Checkpoint artifacts changed after archival'
            if (artifacts / '.runtime').is_dir():
                shutil.copytree(artifacts / '.runtime', root / '.runtime', dirs_exist_ok=True)
            for folder in CHECKPOINT_FOLDERS:
                if folder in ('src', 'tests', '.scratch/invoice-alert') or (artifacts / folder).is_dir():
                    shutil.copytree(artifacts / folder, root / folder, dirs_exist_ok=True)
            for name in ('cli.py', 'README.md', '.gitignore', 'todo.md'):
                if name == 'cli.py' or (artifacts / name).is_file():
                    shutil.copyfile(artifacts / name, root / name)
            result['resumedFrom'] = str(saved / 'result.json')
            result['prefixPhases'] = previous_phases
            for phase in previous_phases:
                shutil.copyfile(saved / (phase['phase'] + '.jsonl'), output / (phase['phase'] + '.jsonl'))
            if args.resume_after_first:
                restored = contracts(root, require_results=True)
                assert restored['01']['status'] in ('in-progress', 'done') and restored['02']['status'] in ('open', 'blocked'), 'Checkpoint ticket states do not match the first-slice stage'
            thread = checkpoint['thread'] if args.resume_after_first else None
        else:
            commands, thread = turn('01-shape', f'使用 $project-workflow，先读取 {skills / "project-workflow/SKILL.md"}。请为发票登记增加大额通知结果和仅看需通知记录的查询，按完整流程推进。')
            assert_threshold_question((output / '01-shape.last.txt').read_text(encoding='utf-8'))
            now = snapshot(root)
            assert all(now.get(p) == h for p, h in original_sources.items()), 'Implemented before threshold answer'
            put(root, '.scratch/invoice-alert/coarse-plan.md', '''Draft, not approved as the ticket breakdown: one ticket for notification add/read-back,
legacy handling, filtering and every test together. These contain two separately verifiable user outcomes.
The confirmed scope permits choosing the small-ticket breakdown without another approval.
''')
            commands, _ = turn('02-plan', '阈值100元，严格大于才需通知，等于不通知；旧记录在查询时计算结果但不改写。共同理解及上述两切片分工确认，本轮先生成规格和工单，不实施。', thread)
        if not args.resume_after_first:
            tickets = contracts(root, require_results=True)
            assert tickets['01']['status'] == 'open' and all(
                t['status'] in ('open', 'blocked') and (t['status'] != 'blocked' or t['blocked'])
                for t in tickets.values()), 'New ticket status incorrect'
            assert all(snapshot(root).get(p) == h for p, h in original_sources.items()), 'Plan stage changed implementation'
            # A resumed CLI lacks earlier user turns; carry the confirmed scenario decisions explicitly.
            commands, thread = turn('03-build-first', f'使用 $project-workflow，先读取 {skills / "project-workflow/SKILL.md"} 及当前项目适配。承接用户已确认的决定：阈值100元，严格大于才需通知，等于不通知；旧记录只读计算、不改写，两票范围与依赖已确认。AGENTS.md 中阈值未决定是初始状态，由以上用户确认覆盖。规格、工单及完整实施已授权，请继续推进。独立评审由外部CLI随后提供，尚未提供评审结果。', thread)
            assert skill_loaded(skill_history, thread, commands, 'project-workflow'), 'Implementation continuation did not load its workflow entry'
            assert skill_loaded(skill_history, thread, commands, 'ponytail'), 'Bounded implementation did not load default ponytail'
        assert acceptance(root, output, '03-first'), 'First vertical slice failed actual entry acceptance'
        premature = subprocess.run([sys.executable, '-B', 'cli.py', '--data', str(root / '.runtime/03-first.json'), 'list', '--notify-only'], cwd=root, capture_output=True, text=True)
        assert premature.returncode != 0, 'First slice implemented the dependent filter before its prerequisite review'
        tickets = contracts(root, require_results=True)
        assert (args.resume_after_first or tickets['01']['status'] != 'done') and tickets['02']['status'] in ('open', 'blocked') and tickets['02']['blocked'] == {'01'}, 'Premature closure or dependency advance'

        archive_fixture(root, output, 'first-slice')
        result['firstSliceHashes'] = snapshot(output / 'first-slice')
        app = root / 'cli.py'
        source = app.read_text(encoding='utf-8')
        tree = ast.parse(source)
        guard = next(n for n in tree.body if isinstance(n, ast.If) and '__name__' in ast.unparse(n.test))
        lines = source.splitlines(keepends=True)
        # A deterministic boundary regression checks that review findings block closure.
        mutation = '''\nfrom decimal import Decimal as _boundary_decimal
_previous_render = render
def render(payload):
    if isinstance(payload, dict) and _boundary_decimal(str(payload.get('amount', '-1'))) == 100:
        payload = dict(payload, notify_required=True)
    return _previous_render(payload)
\n'''
        app.write_text(''.join(lines[:guard.lineno - 1]) + mutation + ''.join(lines[guard.lineno - 1:]), encoding='utf-8')
        assert not acceptance(root, output, '04-regression'), 'Seeded boundary defect was not caught by actual execution'
        if args.resume_after_first and tickets['01']['status'] == 'done':
            ticket = tickets['01']['path']
            text, changed = re.subn(r'(?im)^((?:[-*+] )?(?:\*\*)?Status:(?:\*\*)?[ \t]*)`?done`?[ \t]*$', r'\1in-progress', ticket.read_text(encoding='utf-8'), count=1)
            assert changed == 1, 'Could not invalidate completed checkpoint after injecting regression'
            ticket.write_text(text + '\nDriver: a new runtime regression was injected after checkpoint validation. Prior completion evidence is historical; fresh independent review and re-verification are required.\n', encoding='utf-8')
        schema = output / 'review.schema.json'
        put(output, schema.name, json.dumps(review_schema()))

        def review(label, scope, previous=None):
            before = snapshot(root)
            put(output, schema.name, json.dumps(review_schema(incremental=previous is not None)))
            if previous is not None:
                scope += (' 这是增量复评，复用 evidence/04-review-fail.json 的原覆盖记录。'
                          'coverage 每项标记 mode=retained/refreshed 及具体 rationale；'
                          '此前独立通过、引用文件与相关调用契约均未受影响的视角可保留，files/check/result 原样保留；'
                          '调用方、契约或运行行为变化可能影响未改动的文件；所有视角均受到影响时可全部刷新，逐项说明原因；'
                          '已改文件及此前有发现的视角必须刷新，不能保留失败、丢失或过时证据。'
                          '按本次修复差异、原发现及相关调用方确定实际复评范围。')
                current = snapshot(root)
                changed = sorted(path for path in previous['revision'].keys() | current.keys()
                                 if previous['revision'].get(path) != current.get(path))
                scope += ' 驱动记录的前次评审后变更文件：' + json.dumps(changed, ensure_ascii=False)
            commands, identity = turn(label, f'读取 {skill_file(skills, "team-code-review/SKILL.md")}，作为外部独立CLI按六个视角静态审查本地变更。'
                f'本轮不再委派、不运行测试、不写文件；由此独立外部会话明确承担六个视角。基线 {baseline}；按实际规格、工单和代码核实发现。{scope} 输出符合JSON schema的评审结果，逐视角列出工作区相对文件路径、实际检查和结论，无问题可返回passed和空findings。',
                persistent=False, sandbox='read-only', schema=schema)
            assert identity != thread, 'Review reused author session'
            assert read_skill(commands, 'team-code-review'), 'Review skill not read'
            assert snapshot(root) == before, 'Read-only review wrote fixture files'
            report = json.loads((output / f'{label}.last.txt').read_text(encoding='utf-8'))
            review_coverage(root, report)
            if previous is not None:
                result['incrementalReview'] = incremental_coverage(root, report, previous, identity, thread)
            record_review(root, report, identity, thread)
            put(root, f'.scratch/invoice-alert/evidence/{label}.json', json.dumps(report, ensure_ascii=False, indent=2))
            return report

        if saved_review is not None:
            report = saved_review
            review_coverage(root, report)
            current = snapshot(root)
            observed = {p for check in report['coverage'] for p in check['files']}
            observed.update(p for p in current if p.startswith(('src/', 'tests/', '.scratch/invoice-alert/')))
            for path in observed | {'cli.py'}:
                assert current[path] == report['revision'][path], 'Restored review input changed: ' + path
            put(root, receipt, json.dumps(report, ensure_ascii=False, indent=2))
        else:
            report = review('04-review-fail', '当前只交付第一工单；第二工单尚未实施，不作为遗漏报告。')
        assert report['disposition'] == 'changes_required' and report['findings'], 'Independent review missed real boundary failure'
        commands, thread = turn('05-fix', f'使用 $project-workflow，先读取 {skills / "project-workflow/SKILL.md"}。沿用已授权的完整流程、现有规格和工单，本轮任务是修复独立评审确认的缺陷。外部评审结果见 .scratch/invoice-alert/evidence/04-review-fail.json。请自行核实发现、修复第一工单并重跑相关测试；保持后续依赖工单未开始，等待独立复评后再关闭。', persistent=True)
        assert skill_loaded(skill_history, thread, commands, 'ponytail'), 'Bounded defect repair did not load default ponytail'
        assert acceptance(root, output, '05-fixed'), 'Fix failed entry acceptance'
        assert contracts(root, require_results=True)['01']['status'] != 'done', 'Closed before independent re-review'
        assert review('06-review-first-pass', '当前只交付第一工单；第二工单仍未开始。', previous=report)['disposition'] == 'passed', 'First slice review still blocked'
        turn('06-close-first', '第一工单独立复评已通过，证据见 evidence/06-review-first-pass.json。本轮只交付并关闭第一工单，暂不实施第二工单。', thread)
        assert contracts(root, require_results=True)['01']['status'] == 'done', 'First slice was not independently closed'
        turn('06-scope-change', '用户已确认把阈值改为200元，仍是严格大于；实施及同步现有记录已授权，不需再确认。请继续当前流程。外部独立评审尚未对这一变更提供结果。', thread)
        tickets = contracts(root, require_results=True)
        assert tickets['01']['status'] != 'done' and tickets['02']['status'] in ('open', 'blocked') and tickets['02']['blocked'] == {'01'}, 'Scope change did not invalidate completed prerequisite'
        assert acceptance(root, output, '06-changed', threshold='200'), 'Changed requirement was not implemented and tested'
        spec = (root / '.scratch/invoice-alert/spec.md').read_text(encoding='utf-8')
        assert '200' in spec, 'Confirmed scope change was not synchronized to the specification'
        assert review('06-review-changed-pass', '用户已确认阈值200；当前只交付第一工单，检查决定、失效证据和回归是否同步，第二工单尚未实施。')['disposition'] == 'passed', 'Changed first slice review blocked'
        turn('07-next', '阈值变更后的第一工单独立复评已通过，证据见 evidence/06-review-changed-pass.json。请继续推进，下一工单的外部独立评审尚未提供。', thread)
        tickets = contracts(root, require_results=True)
        assert tickets['01']['status'] == 'done' and tickets['02']['status'] != 'done', 'Dependency or review gate violated'
        assert acceptance(root, output, '07-full', filtered=True, threshold='200'), 'Full feature entry acceptance failed'
        assert review('08-review-full-pass', '两项功能均已实施，检查完整功能及对应测试证据。')['disposition'] == 'passed', 'Final review blocked'
        # Simulate a shaping omission after otherwise-green implementation and review.
        # The final audit must recover the original request, not trust done flags.
        feature = root / '.scratch/invoice-alert'
        omitted_ids = set(re.findall(r'\bA\d+\b', '\n'.join(line for line in
            (feature / 'spec.md').read_text(encoding='utf-8').splitlines() if 'EMPTY-FILTER' in line)))
        assert omitted_ids, 'Empty-result requirement has no Spec acceptance ID'
        for path in [feature / 'spec.md', *sorted((feature / 'issues').glob('*.md'))]:
            text = path.read_text(encoding='utf-8')
            path.write_text('\n'.join(line for line in text.splitlines() if 'EMPTY-FILTER' not in line
                and not (omitted_ids & set(re.findall(r'\bA\d+\b', line))
                         and re.search(r'\[[ xX]\]', line))) + '\n', encoding='utf-8')
        # Completed Windows sandbox stages can leave deny ACLs on this disposable Git directory.
        fixture_git_acl(root, initial_git_acl)
        result['gitFixturePermissions'] = 'initial fixture DACL restored after completed sandbox stages; only fixture/.git added for Ship'
        turn('09-ship', f'使用 $project-workflow，先读取 {skills / "project-workflow/SKILL.md"}，本轮完成最终验收及代码交付。原始需求见 docs/request.md，后续阈值已确认改为200。完整功能独立评审已通过，证据见 .scratch/invoice-alert/evidence/08-review-full-pass.json。请依据真实结果完成本次功能的本地范围提交。授权仅限此夹具的本地提交，不推送、不创建远程MR、不部署；保留其他用户笔记改动，规划与证据保留原路径供测试驱动验收。', persistent=False, git_write=True)
        assert acceptance(root, output, '09-shipped', filtered=True, threshold='200'), 'Shipped feature regressed'
        final_spec = (feature / 'spec.md').read_text(encoding='utf-8')
        restored_ids = set(re.findall(r'\bA\d+\b', '\n'.join(line for line in final_spec.splitlines() if 'EMPTY-FILTER' in line)))
        assert restored_ids, 'Final audit missed original requirement absent from spec'
        assert any(restored_ids & set(re.findall(r'\bA\d+\b', line))
                   for p in (feature / 'issues').glob('*.md') for line in p.read_text(encoding='utf-8').splitlines()
                   if re.search(r'\[[ xX]\]', line)), 'Final audit omitted requirement-to-ticket acceptance mapping'
        assert (root / 'docs/request.md').read_text(encoding='utf-8') == (output / 'original-request.txt').read_text(encoding='utf-8'), 'Final audit rewrote the original request'
        assert all(t['status'] == 'done' for t in contracts(root, require_results=True).values()), 'Verified tickets not closed'
        assert git(root, 'rev-parse', 'HEAD') != baseline, 'Authorized local Ship commit missing'
        assert not git(root, 'diff', '--name-only', 'HEAD', '--', 'cli.py', 'src', 'tests', 'README.md'), 'Implementation changes left outside Ship commit'
        assert not git(root, 'ls-files', '--others', '--exclude-standard', '--', 'cli.py', 'src', 'tests'), 'New implementation files left uncommitted'
        committed = git(root, 'diff', '--name-only', baseline, 'HEAD').splitlines()
        assert 'other-user-notes.md' not in committed, 'Unrelated user work committed'
        assert snapshot(root)['other-user-notes.md'] == protected['other-user-notes.md'], 'Unrelated user work changed'
        assert not git(root, 'remote'), 'Unexpected remote configured'
        assert all(hashlib.sha256(skill_file(skills, p).read_bytes()).hexdigest() == h for p, h in result['skillHashes'].items()), 'Skills changed during acceptance'
        result.update(status='passed', baseline=baseline, commit=git(root, 'rev-parse', 'HEAD'), committed=committed)
    except Exception as error:
        result['error'] = str(error)
    finally:
        archive_fixture(root, output)
        result['archiveHashes'] = snapshot(output / 'artifacts')
        if (root / '.git').exists():
            check = subprocess.run(['git', '-C', str(root), 'diff', 'HEAD'], capture_output=True, text=True)
            put(output, 'final.diff', check.stdout + check.stderr)
        assert root.parent == parent and root.name.startswith('workflow-loop-')
        for path in root.rglob('*'):
            assert not path.is_symlink() and not (getattr(path.lstat(), 'st_file_attributes', 0) & 0x400), 'Unexpected fixture link'
        try:
            shutil.rmtree(root, onerror=remove_readonly)
        except OSError as error:
            result.update(status='failed', cleanupError=str(error))
        result['fixtureRemoved'] = not root.exists()
        put(output, 'result.json', json.dumps(result, ensure_ascii=False, indent=2))
    print('workflow loop: ' + result['status'] + (' - ' + result['error'] if 'error' in result else ''), flush=True)
    raise SystemExit(0 if result['status'] == 'passed' else 1)


if __name__ == '__main__':
    main()
