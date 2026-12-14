"""A single bounded, fresh Codex CLI design or review. No resume or retry."""
import argparse
import ast
from io import StringIO
import tokenize
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
from role_spawn import MODE_DECLARATION, find_rollout
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import tempfile
import tomllib

LIMITS = {'design': 1, 'review': 1, 'recheck': 2}
MAX_BYTES = 96000


class Blocked(RuntimeError):
    """Pending human resolution. Never retry automatically."""


def home():
    return Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')).resolve()


def checkout_root(root):
    root = root.resolve()
    if any((path / '.git').exists() for path in (root, *root.parents)):
        return Path(subprocess.check_output(
            ['git', '-C', str(root), 'rev-parse', '--show-toplevel'],
            text=True, timeout=10).strip()).resolve(strict=True)
    return root


def resolve_task(root, task, task_record):
    if not task_record:
        if not task:
            raise Blocked('Supply --task-record or the original --task ID')
        return task, None
    record = (root / task_record).resolve(strict=True)
    relative = record.relative_to(checkout_root(root)).as_posix()
    if not record.is_file() or record.stat().st_size > MAX_BYTES:
        raise Blocked('Expected an existing project task record')
    declared = re.findall(r'(?im)^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?(?:Task ID|工单编号)'
                          r'(?:\*\*)?[ \t]*[:：](?:\*\*)?[ \t]*\x60?([\w./:#-]+)\x60?[ \t]*$',
                          record.read_text(encoding='utf-8-sig'))
    if len(declared) > 1:
        raise Blocked('Task record declares more than one task ID')
    number = re.fullmatch(r'(\d{2,})-.+\.md', record.name, re.I) if record.parent.name == 'issues' else None
    if declared:
        original = declared[0]
    else:
        identity = f'{Path(relative).parent.as_posix()}/{number[1]}' if number else relative
        original = 'local:' + identity
        if not re.fullmatch(r'[\w][\w./:#-]{0,159}', original):
            original = 'local-sha256:' + hashlib.sha256(identity.encode()).hexdigest()
    if task and task.casefold() != original.casefold():
        raise Blocked('Use the original task ID from the task record')
    return original, relative


def material_hash(path, text):
    text = text.replace('\r\n', '\n')
    if Path(path).suffix.lower() == '.py':
        try:
            tree = ast.parse(text, type_comments=True)
            comments = [piece.string for piece in tokenize.generate_tokens(StringIO(text).readline)
                        if piece.type == tokenize.COMMENT]
        except (SyntaxError, tokenize.TokenError):
            pass  # Keep raw text when a semantic comparison is unavailable.
        else:
            # Directives can depend on line placement. Keep their original source.
            if not any(re.search(r'(?i)\b(?:type|noqa|fmt|pragma|lint|pylint|ruff|pyright)\b', c)
                       for c in comments):
                text = json.dumps([ast.dump(tree, include_attributes=False), comments])
    return hashlib.sha256(text.encode()).hexdigest()


def project_id(root):
    # Worktrees share their repository's budget. Non-Git tasks use the project root.
    root = root.resolve()
    if any((p / '.git').exists() for p in (root, *root.parents)):
        common = subprocess.check_output(['git', '-C', str(root), 'rev-parse', '--path-format=absolute',
                                          '--git-common-dir'], text=True, timeout=10).strip()
        root = Path(common).resolve(strict=True)
    return os.path.normcase(str(root))


class Budget:
    def __init__(self, db, project, task, *, deduplicate_tasks=True, origin=None):
        if not re.fullmatch(r'[\w][\w./:#-]{0,159}', task):
            raise Blocked('Use a stable ticket or confirmed task ID')
        self.db = db
        self.deduplicate_tasks = deduplicate_tasks
        self.origin = origin
        self.key = (project, task.casefold())

    def reserve(self, phase, digest, inputs=None, *, review_target='implementation', material=None):
        if phase not in LIMITS or review_target not in ('design', 'implementation'):
            raise Blocked('Unknown phase')
        with closing(sqlite3.connect(self.db, timeout=5)) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('''CREATE TABLE IF NOT EXISTS calls(
                id INTEGER PRIMARY KEY, project TEXT NOT NULL, task TEXT NOT NULL,
                phase TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
                started TEXT DEFAULT CURRENT_TIMESTAMP, thread TEXT UNIQUE)''')
            if 'review_target' not in {column[1] for column in conn.execute('PRAGMA table_info(calls)')}:
                # Existing reviews consumed the same budget and concerned implementation.
                conn.execute("ALTER TABLE calls ADD COLUMN review_target TEXT NOT NULL DEFAULT 'implementation'")
            if self.origin:
                conn.execute('''CREATE TABLE IF NOT EXISTS task_origins(
                    project TEXT NOT NULL, record TEXT NOT NULL, task TEXT NOT NULL,
                    PRIMARY KEY(project, record))''')
                bound = conn.execute('SELECT task FROM task_origins WHERE project=? AND record=?',
                                     (self.key[0], self.origin)).fetchone()
                if bound and bound[0] != self.key[1]:
                    raise Blocked('This record is bound to its original task ID in the review budget')
            rows = conn.execute('''SELECT phase,digest,state,review_target FROM calls
                                   WHERE project=? AND task=?''', self.key).fetchall()
            if any(state != 'returned' for _, _, state, _ in rows):
                raise Blocked('A design or review attempt is running, interrupted or failed. Stop and reconcile it.')
            phases = [p for p, _, _, _ in rows]
            if phase == 'design' and rows:
                raise Blocked('Design must precede the first review')
            if phase == 'recheck' and 'review' not in phases:
                raise Blocked('No completed initial review')
            reviews = [target for step, _, _, target in rows if step != 'design']
            if phase != 'design' and review_target == 'design':
                if 'implementation' in reviews:
                    raise Blocked('Design review must precede implementation review')
                if len(reviews) >= LIMITS['review'] + LIMITS['recheck'] - 1:
                    raise Blocked('Reserve the final review slot for implementation')
            if any(digest == prior and (step == 'design') == (phase == 'design') and target == review_target
                   for step, prior, _, target in rows):
                raise Blocked('Already examined these inputs. Reuse the existing evidence.')
            if phases.count(phase) >= LIMITS[phase]:
                raise Blocked('Task review budget exhausted. Keep the gate pending and report remaining issues.')
            conn.execute('CREATE TABLE IF NOT EXISTS inputs(call_id INTEGER PRIMARY KEY, hashes TEXT NOT NULL)')
            conn.execute('CREATE TABLE IF NOT EXISTS review_material(call_id INTEGER PRIMARY KEY, hashes TEXT NOT NULL)')
            if material and self.deduplicate_tasks:
                others = conn.execute('''SELECT calls.digest, inputs.hashes, review_material.hashes FROM calls
                    LEFT JOIN inputs ON calls.id=inputs.call_id
                    LEFT JOIN review_material ON calls.id=review_material.call_id
                    WHERE project=? AND task!=? AND (phase='design')=? AND review_target=?''',
                    (*self.key, phase == 'design', review_target)).fetchall()
                for old_digest, old_inputs, old_material in others:
                    if (old_digest == digest or (old_inputs and json.loads(old_inputs) == inputs)
                            or (old_material and json.loads(old_material) == material)):
                        raise Blocked('Another task already reserved this material. Reuse the original task record.')
            if inputs and phase == 'recheck':
                history = conn.execute('''SELECT inputs.hashes, review_material.hashes FROM calls
                    LEFT JOIN inputs ON calls.id=inputs.call_id
                    LEFT JOIN review_material ON calls.id=review_material.call_id
                    WHERE project=? AND task=? AND phase!='design' AND review_target=?
                    ORDER BY calls.id DESC''', (*self.key, review_target)).fetchall()
                if any(row[0] is None for row in history):
                    raise Blocked('The saved review lacks an input manifest. Reconcile the original evidence.')
                previous = [json.loads(row[0]) for row in history]
                if previous and not any(k in inputs and inputs[k] != h for k, h in previous[0].items()):
                    raise Blocked('No previously examined file changed. Check the scope and evidence.')
                for old in previous:
                    shared_paths = old.keys() & inputs.keys()
                    if shared_paths and all(inputs[k] == old[k] for k in shared_paths):
                        raise Blocked('Already examined these inputs. Extra files do not reopen a prior revision.')
                if material:
                    for _, semantic in history:
                        if semantic:
                            old = json.loads(semantic)
                            shared = old.keys() & material.keys()
                            if shared and all(material[key] == old[key] for key in shared):
                                raise Blocked('Material revision already examined. Formatting alone does not reopen it.')
            number = conn.execute('''INSERT INTO calls(project,task,phase,digest,review_target,state)
                                     VALUES (?,?,?,?,?,'running')''',
                                  (*self.key, phase, digest, review_target)).lastrowid
            if inputs:
                conn.execute('INSERT INTO inputs VALUES (?, ?)', (number, json.dumps(inputs)))
            if material:
                conn.execute('INSERT INTO review_material VALUES (?, ?)', (number, json.dumps(material)))
            if self.origin:
                conn.execute('INSERT OR IGNORE INTO task_origins VALUES (?, ?, ?)',
                             (self.key[0], self.origin, self.key[1]))
            return number

    def finish(self, number, thread):
        with closing(sqlite3.connect(self.db, timeout=5)) as conn, conn:
            changed = conn.execute("""UPDATE calls SET state=?,thread=?
                                      WHERE id=? AND project=? AND task=? AND state='running'""",
                                   ('returned' if thread else 'failed', thread, number, *self.key))
            if changed.rowcount != 1:
                raise Blocked('Reservation missing. Keep the review pending.')


def parse_excerpt(value):
    match = re.fullmatch(r'(.+):([1-9]\d{0,7})-([1-9]\d{0,7})', value)
    if not match or int(match[2]) > int(match[3]):
        raise Blocked('Use --evidence-lines PATH:START-END with a valid inclusive range')
    return match[1], int(match[2]), int(match[3])


def read_excerpt(path, start, end, remaining):
    selected = bytearray()
    with path.open('rb') as stream:
        for number, line in enumerate(stream, 1):
            if number >= start:
                if len(line) > remaining - len(selected):
                    raise Blocked('Selected evidence exceeds the review size limit')
                selected.extend(line)
            if number == end:
                return bytes(selected)
    raise Blocked(f'Evidence range exceeds the file: {path.name}:{start}-{end}')


def snapshot(root, files, *, evidence_base=None, evidence_lines=()):
    """Only evidence files affect deduplication, never the brief, agent name or model."""
    root = root.resolve()
    base = evidence_base.resolve() if evidence_base is not None else checkout_root(root)
    data = {}
    remaining = MAX_BYTES
    for name in files:
        path = (root / name).resolve()
        key = path.relative_to(base).as_posix()
        if key in data or not path.is_file() or path.stat().st_size > remaining:
            raise Blocked('Supply unique project files within the review size limit')
        content = path.read_bytes()
        remaining -= len(content)
        data[key] = content.decode('utf-8')
    for spec in evidence_lines:
        name, start, end = parse_excerpt(spec)
        path = (root / name).resolve()
        relative = path.relative_to(base).as_posix()
        key = f'{relative}#L{start}-L{end}'
        if key in data or relative in data or not path.is_file():
            raise Blocked('Supply distinct evidence excerpts from project files')
        content = read_excerpt(path, start, end, remaining)
        remaining -= len(content)
        data[key] = content.decode('utf-8')
    if not data or remaining < 0:
        raise Blocked('Invalid evidence size')
    body = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest(), body


def run_once(budget, phase, root, files, launch, *, review_target='implementation', authors=(), evidence=(), evidence_lines=()):
    files = tuple(files)
    all_files = (*files, *evidence)
    if not files:
        raise Blocked('Identify the material review files')
    digest, body = snapshot(root, all_files, evidence_lines=evidence_lines)
    contents = json.loads(body)
    material = json.loads(snapshot(root, files)[1]) if evidence or evidence_lines else contents
    if any(contents.get(path) != value for path, value in material.items()):
        raise Blocked('Material changed while collecting the review snapshot')
    hashes = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in material.items()}
    semantic = {key: material_hash(key, value) for key, value in material.items()}
    number = budget.reserve(phase, digest, hashes, review_target=review_target, material=semantic)
    try:
        result = launch(body)
        if not result.get('thread') or not result.get('answer'):
            raise Blocked('Missing independent session or response')
        if phase != 'design' and result['thread'].casefold() in authors:
            raise Blocked('The review session is a declared author of the submitted work')
        if snapshot(root, all_files, evidence_lines=evidence_lines)[0] != digest:
            raise Blocked('Review inputs changed during execution')
        budget.finish(number, result['thread'])
    except BaseException:
        budget.finish(number, None)
        raise
    return dict(result, phase=phase, inputSha256=digest, reservation=number, task=budget.key[1])


def verify_runtime(thread, model, effort, answer, prompt):
    path = find_rollout(home(), thread)
    if path is None:
        raise Blocked('Missing or ambiguous CLI runtime evidence')
    events = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line]
    settings = [(e['payload'].get('model'), e['payload'].get('effort', e['payload'].get('reasoning_effort')))
                for e in events if e['type'] == 'turn_context']
    if settings != [(model, effort)] or events[0]['payload'].get('id') != thread:
        raise Blocked(f'Unexpected runtime settings or thread: {settings}')
    actual_prompts = (part.get('text', '').replace('\r\n', '\n') for e in events
                      if e['type'] == 'response_item' and e['payload'].get('role') == 'user'
                      for part in e['payload'].get('content', []) if part.get('type') == 'input_text')
    if prompt.replace('\r\n', '\n') not in actual_prompts:
        raise Blocked('Brief or snapshot differs from the recorded request')
    final = [e['payload'] for e in events if e['type'] == 'response_item'
             and e['payload'].get('role') == 'assistant' and e['payload'].get('phase') == 'final_answer']
    if len(final) != 1 or ''.join(c.get('text', '') for c in final[0]['content']).strip() != answer.strip():
        raise Blocked('No matching final answer in runtime evidence')
    if any(e['type'] == 'response_item' and e['payload'].get('type', '').endswith('_call') for e in events):
        raise Blocked('Architect attempted a tool call')


def cli_answer(events):
    threads = [e['thread_id'] for e in events if e['type'] == 'thread.started']
    completed = [e for e in events if e['type'] == 'turn.completed']
    messages = [e['item']['text'] for e in events if e['type'] == 'item.completed'
                and e['item']['type'] == 'agent_message']
    if (len(threads) != 1 or len(completed) != 1 or not messages or not messages[-1].strip()
            or any(e['type'] in ('error', 'turn.failed') for e in events)):
        raise Blocked('Incomplete or failed CLI turn. No automatic retry.')
    return threads[0], messages[-1], completed[0].get('usage', {})


def stop_process(process):
    if os.name == 'nt' and process.poll() is not None:
        # Never taskkill a PID which can already have been recycled.
        raise Blocked('CLI exited before cleanup. Verify remaining descendants before proceeding.')
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'],
                           capture_output=True, timeout=8, check=True)
        else:
            import signal
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        raise Blocked('CLI tree termination unconfirmed. Verify locally before proceeding.') from exc


def launch_cli(root, prompt, model, effort):
    cli = shutil.which('codex.cmd' if os.name == 'nt' else 'codex')
    if not cli and os.name == 'nt':
        cli = shutil.which('codex.exe')
    if not cli:
        raise Blocked('Codex CLI unavailable')
    command = [cli]
    if cli.lower().endswith('.cmd'):
        # Launch the npm CLI directly, without passing project paths through cmd.exe.
        package = Path(cli).parent / 'node_modules/@openai/codex'
        native = list(package.glob('node_modules/@openai/codex-win32-*/vendor/*/bin/codex.exe'))
        if len(native) == 1:
            command = [str(native[0])]
        elif (package / 'bin/codex.js').is_file() and (node := shutil.which('node.exe')):
            command = [node, str(package / 'bin/codex.js')]
        elif exe := shutil.which('codex.exe'):
            command = [exe]
        else:
            raise Blocked('Native Codex CLI or Node entry point required')
    args = [*command, '-C', str(root), '-a', 'never', '-s', 'read-only', '-m', model,
            '-c', f'model_reasoning_effort="{effort}"', '-c', 'agents.enabled=false',
            '-c', 'features.multi_agent=false', '-c', 'features.shell_tool=false',
            '-c', 'web_search="disabled"']
    config = home() / 'config.toml'
    if config.exists():
        for name in tomllib.loads(config.read_text(encoding='utf-8')).get('mcp_servers', {}):
            if not re.fullmatch(r'[\w-]+', name):
                raise Blocked('Unsupported MCP server name')
            args.extend(['-c', f'mcp_servers.{name}.enabled=false'])
    if os.name == 'nt':
        args += ['-c', 'windows.sandbox=elevated']
    args.extend(['exec', '--json', '--skip-git-repo-check', '-'])
    env = os.environ.copy()
    for key in ('CODEX_WINDOWS_REGISTERED_CORE', 'CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY',
                'CODEX_APP_RUNTIME_CLI_PATH', 'CODEX_APP_TOOLS_PIPE_PATH', 'CODEX_SHELL',
                'CODEX_INTERNAL_ORIGINATOR_OVERRIDE'):
        env.pop(key, None)
    started = time.monotonic()
    # A file avoids a blocking stdin pipe write before the Windows timeout starts.
    with tempfile.TemporaryFile('w+b') as source:
        source.write(prompt.replace('\r\n', '\n').encode('utf-8'))
        source.seek(0)
        process = subprocess.Popen(args, cwd=root, env=env, stdin=source, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, encoding='utf-8', errors='replace',
                                   start_new_session=os.name != 'nt')
        try:
            stdout, stderr = process.communicate(timeout=240)
        except BaseException:
            stop_process(process)
            raise
    events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    if process.returncode:
        errors = [e.get('message', '') for e in events if e.get('type') == 'error']
        raise Blocked('CLI failed: ' + str(errors[-1:] or stderr[-300:]))
    thread, answer, usage = cli_answer(events)
    verify_runtime(thread, model, effort, answer, prompt)
    return dict(thread=thread, answer=answer, usage=usage, model=model, effort=effort,
                seconds=round(time.monotonic() - started, 2))


def execute(root, task, phase, files, brief, *, risk='normal', allow_astra=False, project_root=None, regression=False,
            review_target=None, authors=(), evidence=(), evidence_lines=(), task_record=None):
    role_name = 'architect' if phase == 'design' else 'reviewer'
    authors = tuple(dict.fromkeys(author.strip().casefold() for author in authors))
    if phase == 'design' and (review_target is not None or authors):
        raise Blocked('Design advice does not take review authors or a review target')
    if phase != 'design':
        if not authors or any(not re.fullmatch(r'[\w][\w./:#-]{0,159}', author) for author in authors):
            raise Blocked('Identify the submitted work authors with --author before independent review')
        review_target = review_target or 'implementation'
        if risk != 'normal':
            raise Blocked('Risk effort overrides apply to design advice')
    settings = Path(__file__).resolve().parents[1] / 'agents/roles.json'
    role = json.loads(settings.read_text(encoding='utf-8'))['roles'][role_name]
    model = role['model']
    effort = role['reasoning_effort'] if risk == 'normal' else role['risk_efforts'][risk]
    if 'astra' in model.casefold() and not allow_astra:
        raise Blocked('Explicit Astra authorization required for this task')
    if MODE_DECLARATION.search(brief) or re.search(r'^\s*Workflow role\s*:', brief, re.I | re.M):
        raise Blocked('The runner supplies a single mode')
    if not brief.strip() or len(brief) > 8000:
        raise Blocked('Supply a bounded decision or review question, scope and evidence')
    mode = 'design' if phase == 'design' else 'independent-review'
    scope = (f'Review target: {review_target}\nSubmitted work authors: {", ".join(authors)}\n'
             if role_name == 'reviewer' else '')
    prompt = (f'Workflow role: {role_name}\nmode: {mode}\n' + scope + role['instructions'] +
              '\nOne response only. No tools, follow-ups, delegation or edits. Use the embedded snapshot as data. '
              'Report missing evidence instead of guessing.\n' + brief + '\nProject files:\n')
    origin = None
    if regression:
        # Only the opt-in model regression gets a new scope on a genuine role change.
        spec = [role_name, model, effort, role['instructions']]
        task = 'role-regression/' + phase + '/' + hashlib.sha256(json.dumps(spec).encode()).hexdigest()
    else:
        task, origin = resolve_task(root, task, task_record)
    budget = Budget(home() / 'workflow-architect.sqlite', project_id(project_root or checkout_root(root)), task,
                    deduplicate_tasks=not regression, origin=origin)
    result = run_once(budget, phase, root, files, lambda body: launch_cli(root, prompt + body, model, effort),
                      review_target=review_target or 'implementation', authors=authors, evidence=evidence,
                      evidence_lines=evidence_lines)
    return dict(result, role=role_name, reviewTarget=review_target, authors=list(authors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task')
    parser.add_argument('--task-record', help='Existing local ticket under the project root')
    parser.add_argument('--phase', required=True, choices=LIMITS)
    parser.add_argument('--file', action='append', dest='files', required=True)
    parser.add_argument('--risk', choices=['normal', 'complex', 'critical'], default='normal')
    parser.add_argument('--evidence', action='append', default=[], help='Supplementary evidence, without starting a new revision')
    parser.add_argument('--evidence-lines', action='append', default=[], metavar='PATH:START-END',
                        help='Review only the specified lines of a supplementary evidence file')
    parser.add_argument('--review-target', choices=['design', 'implementation'])
    parser.add_argument('--author', action='append', default=[], help='Known author session ID or human contributor ID')
    parser.add_argument('--allow-astra', action='store_true')
    args = parser.parse_args()
    try:
        receipt = execute(Path.cwd(), args.task, args.phase, args.files, sys.stdin.buffer.read().decode('utf-8'),
                          risk=args.risk, allow_astra=args.allow_astra, review_target=args.review_target, authors=args.author, evidence=args.evidence,
                          evidence_lines=args.evidence_lines, task_record=args.task_record)
    except (Blocked, ValueError, KeyError, OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.exit(1, f'Design or review pending: {exc}\n')
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == '__main__':
    main()
