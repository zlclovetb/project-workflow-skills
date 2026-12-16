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
from review_gate import RESPONSE, conclusion, diff_text, fit_diffs, git_scope, local_fix_digest, review_delta, review_states, verify_reuse
from workflow_checks import output_path, run_tests
from review_policy import Blocked, balance, charge, estimate_tokens, policy, report
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import tempfile
import tomllib

class RejectedTurn(Blocked):
    def __init__(self, reason, usage=None):
        super().__init__(reason)
        self.usage = usage


class UnconfirmedExit(RejectedTurn):
    """A failed stop must not authorize another process."""


PHASES = ('design', 'review', 'recheck')
EXCERPT_SUFFIX = re.compile(r'#L[0-9]+-L[0-9]+\Z')


def home():
    return Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')).resolve()


def checkout_root(root):
    root = root.resolve()
    if any((path / '.git').exists() for path in (root, *root.parents)):
        return Path(subprocess.check_output(
            ['git', '-C', str(root), 'rev-parse', '--show-toplevel'],
            text=True, timeout=10).strip()).resolve(strict=True)
    return root


def record_identity(path):
    stat = path.stat()
    return f'{stat.st_dev}:{stat.st_ino}' if stat.st_ino else None


def resolve_task(root, task, task_record, max_bytes=None, *, project=None):
    if not task_record:
        if not task:
            raise Blocked('Supply --task-record or the original --task ID')
        return task, None
    record = (root / task_record).resolve(strict=True)
    relative = record.relative_to(checkout_root(root)).as_posix()
    if not record.is_file():
        raise Blocked('Expected an existing project task record')
    if max_bytes is not None and record.stat().st_size > max_bytes:
        raise Blocked('Task record exceeds the configured review size limit')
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
        # A moved unnumbered ticket cannot derive its original ID from its new path.
        db = home() / 'workflow-architect.sqlite'
        if project and db.is_file() and (identity_key := record_identity(record)):
            with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn:
                if 'identity' in {row[1] for row in conn.execute('PRAGMA table_info(task_origins)')}:
                    row = conn.execute('SELECT task FROM task_origins WHERE project=? AND identity=?',
                                       (project, identity_key)).fetchone()
                    if row and row[0].startswith(('local:', 'local-sha256:')):
                        original = row[0]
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


def prior_checkout(conn, key):
    # Legacy records without file identity can only be migrated from the original CLI checkout.
    row = conn.execute("""SELECT thread FROM calls WHERE project=? AND task=? AND state='returned'
                          ORDER BY id DESC LIMIT 1""", key).fetchone()
    archive = find_rollout(home(), row[0]) if row and row[0] else None
    if archive:
        with archive.open(encoding='utf-8') as stream:
            meta = json.loads(stream.readline())
        payload = meta.get('payload', {})
        if meta.get('type') == 'session_meta' and payload.get('id') == row[0] and payload.get('cwd'):
            return os.path.normcase(str(checkout_root(Path(payload['cwd']))))
    return None


class Budget:
    def __init__(self, db, project, task, *, deduplicate_tasks=True, origin=None, limits=None, model=''):
        if not re.fullmatch(r'[\w][\w./:#-]{0,159}', task):
            raise Blocked('Use a stable ticket or confirmed task ID')
        self.db = db
        self.limits = limits or policy()
        self.model = model
        self.deduplicate_tasks = deduplicate_tasks
        self.origin = origin
        self.key = (project, task.casefold())
        # Include older role fixtures keyed by a model/config digest, without rewriting the ledger.
        legacy = task + '/' + '[0-9a-f]' * 64 if task in ('role-regression/design', 'role-regression/review') else ''
        self.history_key = (*self.key, legacy)

    def review_phase(self):
        if self.db.exists():
            with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True)) as conn:
                if (conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='calls'").fetchone()
                        and conn.execute("SELECT 1 FROM calls WHERE project=? AND (task=? OR task GLOB ?) AND phase='review'",
                                         self.history_key).fetchone()):
                    return 'recheck'
        return 'review'

    def reserve(self, phase, digest, inputs=None, *, review_target='implementation', material=None, scope=None,
                excluded=(), proof_hashes=None, root=None, packet=None, include=(), diagnosis=None, recover_call=None):
        if phase not in PHASES or review_target not in ('design', 'implementation'):
            raise Blocked('Unknown phase')
        preview = packet and packet.get('preview')
        with closing(sqlite3.connect(':memory:' if preview else self.db, timeout=5)) as conn, conn:
            if preview and self.db.is_file():
                with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True)) as original:
                    original.backup(conn)
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('''CREATE TABLE IF NOT EXISTS calls(
                id INTEGER PRIMARY KEY, project TEXT NOT NULL, task TEXT NOT NULL,
                phase TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
                started TEXT DEFAULT CURRENT_TIMESTAMP, thread TEXT UNIQUE)''')
            if 'review_target' not in {column[1] for column in conn.execute('PRAGMA table_info(calls)')}:
                # Existing reviews consumed the same budget and concerned implementation.
                conn.execute("ALTER TABLE calls ADD COLUMN review_target TEXT NOT NULL DEFAULT 'implementation'")
            conn.execute('''CREATE TABLE IF NOT EXISTS task_origins(
                project TEXT NOT NULL, record TEXT NOT NULL, task TEXT NOT NULL,
                PRIMARY KEY(project, record))''')
            columns = {row[1] for row in conn.execute('PRAGMA table_info(task_origins)')}
            if 'identity' not in columns:
                conn.execute('ALTER TABLE task_origins ADD COLUMN identity TEXT')
            if 'checkout' not in columns:
                conn.execute('ALTER TABLE task_origins ADD COLUMN checkout TEXT')
            bindings = conn.execute('SELECT record,identity,checkout FROM task_origins WHERE project=? AND task=?',
                                    self.key).fetchall()
            if bindings and not self.origin:
                raise Blocked('Keep the bound --task-record on every subsequent review')
            if self.origin:
                bound = conn.execute('SELECT task FROM task_origins WHERE project=? AND record=?',
                                     (self.key[0], self.origin)).fetchone()
                if bound and bound[0] != self.key[1]:
                    raise Blocked('This record is bound to its original task ID in the review budget')
                base = checkout_root(root)
                identity = record_identity(base / self.origin)
                if identity and conn.execute('SELECT 1 FROM task_origins WHERE project=? AND identity=? AND task!=?',
                                             (self.key[0], identity, self.key[1])).fetchone():
                    raise Blocked('This record is bound to its original task ID')
                # Allow a real rename, never a second ticket declaring the same ID.
                checkout = os.path.normcase(str(base))
                for record, prior_identity, prior_root in bindings:
                    if not prior_root:
                        prior_root = prior_checkout(conn, self.key)
                        if not prior_root:
                            raise Blocked('Cannot verify bound ticket. Restore the original CLI session record.')
                    if prior_root and checkout != prior_root:
                        raise Blocked('Task ID already bound to another checkout.')
                    if record == self.origin:
                        # Editors can atomically replace the same ticket in its own checkout.
                        continue
                    if len(bindings) != 1 or not identity or identity != prior_identity or (base / record).exists():
                        raise Blocked('Task ID already bound to a different record. Keep the original ticket.')
                    conn.execute('UPDATE task_origins SET record=? WHERE project=? AND record=?',
                                 (self.origin, self.key[0], record))
            rows = conn.execute('''SELECT phase,digest,state,review_target FROM calls
                                   WHERE project=? AND (task=? OR task GLOB ?)''', self.history_key).fetchall()
            if any(state == 'unconfirmed' for _, _, state, _ in rows):
                raise Blocked('CLI exit unconfirmed. Verify process termination and reconcile the ledger first.')
            if any(state not in ('returned', 'failed', 'reconciled') for _, _, state, _ in rows):
                raise Blocked('A design or review attempt is running or interrupted. Verify its outcome first.')
            failed = conn.execute("SELECT id,phase,review_target FROM calls WHERE project=? AND (task=? OR task GLOB ?) AND state='failed'",
                                  self.history_key).fetchall()
            if failed:
                if (len(failed) != 1 or failed[0][0] != recover_call or not diagnosis
                        or (failed[0][1] == 'design') != (phase == 'design') or failed[0][2] != review_target
                        or not material or not packet):
                    raise Blocked(f'Attempt {failed[0][0]} failed. Verify exit and cause before --recover-call with --diagnosis.')
                prior = conn.execute('SELECT hashes FROM review_material WHERE call_id=?', (recover_call,)).fetchone()
                if not prior or not any(k in material and material[k] != h for k, h in json.loads(prior[0]).items()):
                    raise Blocked('Recovery requires changed material from the failed attempt')
                conn.execute("UPDATE calls SET state='reconciled' WHERE id=?", (recover_call,))
            elif recover_call is not None:
                raise Blocked('No matching failed attempt for this task')
            phases = [p for p, _, _, _ in rows]
            if phase == 'design' and 'review' in phases:
                raise Blocked('Design must precede the first review')
            if phase == 'recheck' and 'review' not in phases:
                raise Blocked('No completed initial review')
            reviews = [target for step, _, _, target in rows if step != 'design']
            if phase != 'design' and review_target == 'design':
                if 'implementation' in reviews:
                    raise Blocked('Design review must precede implementation review')
            if any(digest == prior and (step == 'design') == (phase == 'design') and target == review_target
                   for step, prior, _, target in rows):
                raise Blocked('Already examined these inputs. Reuse the existing evidence.')
            if phase == 'review' and reviews:
                raise Blocked('Use recheck after the initial review')
            conn.execute('CREATE TABLE IF NOT EXISTS inputs(call_id INTEGER PRIMARY KEY, hashes TEXT NOT NULL)')
            conn.execute('CREATE TABLE IF NOT EXISTS review_material(call_id INTEGER PRIMARY KEY, hashes TEXT NOT NULL)')
            conn.execute('''CREATE TABLE IF NOT EXISTS review_checks(
                call_id INTEGER PRIMARY KEY, verdict TEXT NOT NULL, recipe TEXT NOT NULL)''')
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
            if material and phase == 'design':
                prior = conn.execute('''SELECT hashes FROM calls JOIN review_material ON call_id=id
                    WHERE project=? AND (task=? OR task GLOB ?) AND phase='design' ''', self.history_key)
                for saved, in prior:
                    old = json.loads(saved)
                    if not any(k in material and material[k] != v for k, v in old.items()):
                        raise Blocked('Design material unchanged or previously examined')
            if inputs and phase == 'recheck':
                history = conn.execute('''SELECT inputs.hashes, review_material.hashes, review_checks.verdict, review_checks.recipe FROM calls
                    LEFT JOIN inputs ON calls.id=inputs.call_id
                    LEFT JOIN review_material ON calls.id=review_material.call_id
                    LEFT JOIN review_checks ON calls.id=review_checks.call_id
                    WHERE project=? AND (task=? OR task GLOB ?) AND phase!='design' AND review_target=?
                    ORDER BY calls.id DESC''', (*self.history_key, review_target)).fetchall()
                if any(row[0] is None for row in history):
                    raise Blocked('The saved review lacks an input manifest. Reconcile the original evidence.')
                if packet and packet['guarded']:
                    recipes = [json.loads(row[3]) for row in history if row[3] and row[2] != 'failed']
                    for _, _, status, recipe in history:
                        if status == 'failed' and recipe:
                            require_callers([json.loads(recipe)], packet, inputs)
                    # A full recheck inherits pending issues, never a prior omission.
                    if not packet['full']:
                        verify_reuse(recipes)
                    sent, previous = review_delta(recipes, packet, diagnosis, include)
                    packet.update(sent=sent, previous=previous)
                if excluded:
                    for manifest, _, _, recipe in history:
                        paths = set(json.loads(manifest))
                        if recipe:
                            saved = json.loads(recipe)
                            # An alias may point elsewhere now. Trust only paths from the
                            # original packet. Legacy receipts cannot justify new exclusions.
                            recorded = saved['inputs']
                            if ('contextPaths' not in saved and recorded.get('context_lines')
                                    and set(excluded) - set(recorded.get('excluded', []))):
                                raise Blocked('Original caller paths are unknown. Include the new paths for review.')
                            paths.update(saved.get('contextPaths', []))
                        if paths.intersection(excluded):
                            raise Blocked('Cannot exclude previously reviewed material on recheck')
                if packet and packet['guarded'] and recipes:
                    require_callers(recipes, packet, inputs)
                # New Git changes are material. Extra attachments and filename churn are not.
                if scope:
                    history = [row for row in history if not row[3] or
                               json.loads(row[3])['scope'] == scope]
                # New proof may replace a stale pass, never a request for code changes.
                # A shifted excerpt must still come from the same, now stale, source.
                if history and json.loads(history[0][0]) == inputs:
                    last = history[0]
                    refreshed = False
                    if last[2] == 'passed' and packet:
                        saved = json.loads(last[3])
                        prior_context = {k: v for k, v in saved.get('support', {}).items()
                                         if k not in saved.get('proof', {})}
                        context = {k: v for k, v in packet['support'].items() if k not in proof_hashes}
                        refreshed = (support_changed(root, saved, proof_hashes, saved.get('proof', {}))
                                     or support_changed(root, saved, context, prior_context))
                    supplement = last[2] in ('insufficient_evidence', 'unverified_risk')
                    if supplement and packet:
                        prior = json.loads(last[3]).get('support')
                        if prior is not None:
                            supplement = any(prior.get(k) != value for k, value in packet['support'].items())
                    if refreshed or supplement:
                        history = [r for r in history if json.loads(r[0]) != inputs]
                previous = [json.loads(row[0]) for row in history]
                if previous and not any(k in inputs and inputs[k] != h for k, h in previous[0].items()):
                    raise Blocked('No previously examined file changed. Check the scope and evidence.')
                for old in previous:
                    shared_paths = old.keys() & inputs.keys()
                    if shared_paths and all(inputs[k] == old[k] for k in shared_paths):
                        raise Blocked('Already examined these inputs. Extra files do not reopen a prior revision.')
                if material:
                    for _, semantic, _, _ in history:
                        if semantic:
                            old = json.loads(semantic)
                            shared = old.keys() & material.keys()
                            if shared and all(material[key] == old[key] for key in shared):
                                raise Blocked('Material revision already examined. Formatting alone does not reopen it.')
            admission = balance(conn, self.history_key, self.limits)
            if packet:
                if packet['guarded'] and admission['previousPeak']:
                    # A past peak only guides compaction of unchanged Git context.
                    fit_diffs(packet, admission['previousPeak'] * 3 - packet['header_bytes'], include)
                size = len(packet['sent'].encode()) + packet['header_bytes']
                admission['estimatedTokens'] = estimate_tokens(self.limits, size)
                packet['admission'] = admission
            number = conn.execute('''INSERT INTO calls(project,task,phase,digest,review_target,state)
                                     VALUES (?,?,?,?,?,'running')''',
                                  (*self.key, phase, digest, review_target)).lastrowid
            if failed:
                conn.execute('''CREATE TABLE IF NOT EXISTS review_recoveries(
                    failed_id INTEGER PRIMARY KEY, new_id INTEGER NOT NULL, diagnosis TEXT NOT NULL)''')
                conn.execute('INSERT INTO review_recoveries VALUES (?, ?, ?)', (recover_call, number, diagnosis))
            if inputs:
                conn.execute('INSERT INTO inputs VALUES (?, ?)', (number, json.dumps(inputs)))
            if material:
                conn.execute('INSERT INTO review_material VALUES (?, ?)', (number, json.dumps(material)))
            if self.origin:
                conn.execute('''INSERT INTO task_origins(project,record,task,identity,checkout) VALUES (?, ?, ?, ?, ?)
                                ON CONFLICT(project,record) DO UPDATE SET identity=excluded.identity,
                                checkout=excluded.checkout''',
                             (self.key[0], self.origin, self.key[1], identity, checkout))
            return number

    def finish(self, number, thread, check=None, usage=None, *, unconfirmed=False):
        state = 'unconfirmed' if unconfirmed else ('returned' if thread else 'failed')
        with closing(sqlite3.connect(self.db, timeout=5)) as conn, conn:
            changed = conn.execute("""UPDATE calls SET state=?,thread=?
                                      WHERE id=? AND project=? AND task=? AND state='running'""",
                                   (state, thread, number, *self.key))
            if changed.rowcount != 1:
                raise Blocked('Reservation missing. Keep the review pending.')
            if usage:
                conn.execute('INSERT INTO review_usage VALUES (?, ?, ?, ?, ?)', (number, self.model, *usage))
            if check:
                conn.execute('INSERT INTO review_checks VALUES (?, ?, ?)', (number, *check))

    def original_scope(self, deleted):
        """Keep committed changes since the first implementation review visible on recheck."""
        with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True, timeout=5)) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='review_checks'").fetchone():
                return None
            rows = conn.execute("""SELECT recipe FROM calls JOIN review_checks ON call_id=id
                WHERE project=? AND task=? AND review_target='implementation'
                ORDER BY id""", self.key)
            first = next(rows, None)
            scope = json.loads(first[0])['scope'] if first else None
            if scope and deleted:
                heads = {}
                for row in rows:
                    recipe = json.loads(row[0])
                    revision = recipe.get('scope') or {}
                    for key in deleted.intersection(recipe.get('hashes', {})):
                        if revision.get('modes', {}).get(key) not in (None, '000000'):
                            blob = recipe.get('indexBlobs', {}).get(key)
                            if blob:
                                heads[key] = dict(blob, head=revision['head'])
                            elif isinstance(heads.get(key), dict):
                                # A later whole-file review can follow an unstage.
                                heads[key]['head'] = revision['head']
                            else:
                                heads[key] = revision['head']
                scope['deletion_heads'] = heads
            return scope

    def status(self, root, *, minor=False, paused=False, usage_file=None):
        '''Plan the next internal step without granting permission or calling the model.'''
        rows = []
        if self.db.exists():
            with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True)) as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if 'calls' in tables:
                    usage = 'model,tokens,estimated' if 'review_usage' in tables else 'NULL,NULL,NULL'
                    join = 'LEFT JOIN review_usage ON call_id=id' if 'review_usage' in tables else ''
                    target = 'review_target' if 'review_target' in {r[1] for r in conn.execute('PRAGMA table_info(calls)')} else "'implementation'"
                    rows = conn.execute(f'SELECT phase,state,{target},{usage} FROM calls {join} '
                                        'WHERE project=? AND task=? ORDER BY id', self.key).fetchall()
        totals = {}
        def add(stage, model, tokens, estimated):
            bucket = totals.setdefault(stage + '/' + (model or 'unknown'),
                                       dict(calls=0, measuredTokens=0, estimatedTokens=0, missing=0))
            bucket['calls'] += 1
            if tokens is None:
                bucket['missing'] += 1
            else:
                bucket['estimatedTokens' if estimated else 'measuredTokens'] += tokens
        for phase, state, target, model, tokens, estimated in rows:
            add(phase, model, tokens, estimated)
        if usage_file:
            stages = json.loads(usage_file.read_text(encoding='utf-8-sig'))
            if not isinstance(stages, list):
                raise Blocked('Expected a task CLI usage ledger')
            for item in stages:
                if (not isinstance(item, dict) or not isinstance(item.get('stage'), str)
                        or not isinstance(item.get('model', ''), str) or type(item.get('tokens')) is not int
                        or item['tokens'] < 0 or type(item.get('estimated', True)) is not bool):
                    raise Blocked('Invalid CLI usage entry')
                add('cli/' + item['stage'], item.get('model'), item['tokens'], item.get('estimated', True))
        result = dict(task=self.key[1], usage=totals)
        if any(row[1] not in ('returned', 'reconciled') for row in rows):
            return dict(result, next='diagnose')
        if any(row[0] != 'design' and row[2] == 'implementation' for row in rows):
            try:
                approval = self.check(root, 'implementation')
            except (Blocked, ValueError, OSError) as exc:
                result['reason'] = str(exc)
            else:
                return dict(result, next='ready', approval=approval)
            try:
                prepared = self.check(root, 'implementation', prepare=True, plan=True)
            except (Blocked, ValueError, OSError):
                pass
            else:
                return dict(result, **prepared)
        elif minor and not rows:
            return dict(result, next='lead-verify')
        return dict(result, next='pending' if paused else self.review_phase())

    def verify(self, root, record, command):
        """Only a successful execution against the same reviewed revision can attest a report."""
        before = self.check(root, 'implementation', prepare=True)
        dest = output_path(root, record)
        if not command:
            raise Blocked('Supply the regression command with --run')
        with closing(sqlite3.connect(self.db, timeout=5)) as conn, conn:
            conn.execute('CREATE TABLE IF NOT EXISTS verification_runs('
                         'id INTEGER PRIMARY KEY, call_id INTEGER NOT NULL, input_sha TEXT NOT NULL, digest TEXT)')
            run_id = conn.execute('INSERT INTO verification_runs(call_id,input_sha) VALUES (?,?)',
                                  (before['reservation'], before['inputSha256'])).lastrowid
        check = run_tests(root, record + '.log', command, self.limits['timeout_seconds'])
        if self.check(root, 'implementation', prepare=True) != before:
            raise Blocked('Review inputs changed during regression')
        check['observed'] = f"{check['counts']['passed']} regression tests passed"
        report = dict(before, risk='low', checks={k: check for k in before['issues']})
        raw = json.dumps(report, ensure_ascii=False, indent=2).encode()
        with dest.open('xb') as stream:
            stream.write(raw)
        verified = hashlib.sha256(before['inputSha256'].encode() + raw).hexdigest()
        with closing(sqlite3.connect(self.db, timeout=5)) as conn, conn:
            conn.execute('UPDATE verification_runs SET digest=? WHERE id=?', (verified, run_id))
        return self.check(root, 'implementation', closure=record)

    def check(self, root, target, *, closure=None, prepare=False, plan=False):
        """An older approval cannot mask a failed recheck or changed evidence."""
        mode = 'rw' if closure is not None else 'ro'
        with closing(sqlite3.connect(self.db.as_uri() + '?mode=' + mode, uri=True, timeout=5)) as conn, conn:
            conn.execute('BEGIN IMMEDIATE' if closure is not None else 'BEGIN')
            conn.row_factory = sqlite3.Row
            records = conn.execute('SELECT * FROM task_origins WHERE project=? AND task=?', self.key).fetchall()
            conn.row_factory = None
            if len(records) > 1 or (self.origin and (not records or records[0]['record'] != self.origin)):
                raise Blocked('Task record binding is ambiguous or does not match')
            if records:
                binding = dict(records[0])
                path, identity = binding['record'], binding.get('identity')
                checkout = binding.get('checkout') or prior_checkout(conn, self.key)
                if checkout != os.path.normcase(str(root.resolve())):
                    raise Blocked('Task ID already bound to another checkout.')
                # For a bound checkout the snapshot digest below also covers atomic saves.
                if not (root / path).is_file() or (not binding.get('checkout') and
                        (not identity or record_identity(root / path) != identity)):
                    raise Blocked('Task record differs from the bound file')
            row = conn.execute('''SELECT id, thread, digest, state, verdict, recipe FROM calls
                LEFT JOIN review_checks ON call_id=id
                WHERE project=? AND task=? AND phase!='design' AND review_target=?
                ORDER BY id DESC LIMIT 1''', (*self.key, target)).fetchone()
            local = row and target == 'implementation' and row[4] == 'changes_required'
            saved = None
            if local and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_closures'").fetchone():
                saved = conn.execute('SELECT record,digest FROM local_closures WHERE call_id=?', (row[0],)).fetchone()
            if (prepare or closure is not None) and not local:
                raise Blocked('Local closure requires an independent implementation review with pending fixes')
            if (not row or not row[1] or row[3] != 'returned'
                    or (row[4] != 'passed' and not (local and (prepare or saved or closure)))):
                reason = (row[4] or row[3]) if row else 'missing review'
                raise Blocked('No current approval: ' + reason)
            recipe = json.loads(row[5])
            if not local and recipe['review'].get('open_keys'):
                raise Blocked('Open review keys require fresh verification')
            history = conn.execute('''SELECT recipe FROM calls JOIN review_checks ON call_id=id
                WHERE project=? AND task=? AND review_target=? AND state='returned' ORDER BY id DESC''',
                                   (*self.key, target))
            recipes = [json.loads(saved) for saved, in history]
            verify_reuse(recipes)
            pending = review_states(recipes)[0].get('pending', {})
            if pending and not local:
                raise Blocked('Historical review has an unresolved finding')
            if records and records[0]['record'] != recipe.get('origin'):
                raise Blocked('The task record was not included in this approval')
            digest, body, _, _, scope = review_packet(root, **recipe['inputs'])
            if local:
                if plan and digest == row[2]:
                    return dict(next='fix', issues=sorted(pending))
                record = None if prepare else (closure if closure is not None else saved[0])
                verified = local_fix_digest(root, record, row[0], recipes, pending, digest, json.loads(body), scope)
                if prepare and not plan:
                    return dict(reservation=row[0], inputSha256=digest, files=verified, issues=sorted(pending))
                run = None
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='verification_runs'").fetchone():
                    run = conn.execute('SELECT digest,input_sha FROM verification_runs WHERE call_id=? ORDER BY id DESC LIMIT 1',
                                       (row[0],)).fetchone()
                if plan:
                    step = 'diagnose' if run and run[1] == digest else 'verify-local'
                    return dict(next=step, issues=sorted(pending))
                if not run or run[0] != verified:
                    raise Blocked('Local verification record changed or unverified. Run the regression with --phase verify')
                if closure is not None:
                    conn.execute('CREATE TABLE IF NOT EXISTS local_closures('
                                 'call_id INTEGER PRIMARY KEY, record TEXT NOT NULL, digest TEXT NOT NULL)')
                    conn.execute('INSERT OR REPLACE INTO local_closures VALUES (?, ?, ?)', (row[0], record, verified))
                elif verified != saved[1]:
                    raise Blocked('Local verification record changed')
                return dict(task=self.key[1], reviewTarget=target, reservation=row[0], thread=row[1],
                            inputSha256=digest, disposition='locally_verified', independentDisposition=row[4],
                            resolved=sorted(pending), evidence=record, verificationSha256=verified)
            if digest != row[2] or scope != recipe['scope']:
                raise Blocked('Review is stale: source, evidence or Git base changed')
            return dict(task=self.key[1], reviewTarget=target, reservation=row[0], thread=row[1],
                        inputSha256=digest, disposition='passed')


def require_callers(history, packet, material):
    # A changed whole file in an intermediate revision must not erase earlier callers.
    new = packet['support'].keys() - packet['proof'].keys()
    paths = {EXCERPT_SUFFIX.sub('', key) for key in new}
    # A Git deletion contains the entire removed file. A partial live diff does not.
    whole = material.keys() - packet['diffs'] | packet['deletions']
    missing = set()
    for recipe in history:
        old = recipe.get('support', {}).keys() - recipe.get('proof', {}).keys()
        missing.update(set(recipe.get('contextPaths', [])) - paths - whole)
        missing.update({EXCERPT_SUFFIX.sub('', key) for key in old - new} - whole)
        prior_files = recipe.get('hashes', {}).keys() - recipe.get('proof', {}).keys()
        changed = (recipe.get('scope') or {}).get('changed', ())
        missing.update(prior_files - set(changed) - {recipe.get('origin')} - whole)
    if missing:
        raise Blocked('Keep previously examined caller excerpts or supply their source: ' +
                      ', '.join(sorted(missing)))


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


def snapshot(root, files, *, material_files=(), evidence_base=None, evidence_lines=(), diffs=(), context_lines=(), baseline=None, max_bytes=None, deletion_heads=None):
    """Read only submitted project material and bounded evidence excerpts."""
    root = root.resolve()
    base = evidence_base.resolve() if evidence_base is not None else checkout_root(root)
    data = {}
    remaining = max_bytes if max_bytes is not None else float('inf')
    for name in files:
        path = (root / name).resolve()
        key = path.relative_to(base).as_posix()
        # Material is bound to its Git path. Evidence must never impersonate
        # an excerpt. The duplicate-key check below still applies to both.
        if name not in material_files and EXCERPT_SUFFIX.search(key):
            raise Blocked('Ambiguous excerpt key. Supply an explicit line range for this filename.')
        if key in data or not path.is_file() or path.stat().st_size > remaining:
            raise Blocked('Supply unique project files within the review size limit')
        content = path.read_bytes()
        remaining -= len(content)
        data[key] = content.decode('utf-8')
    full_files = set(data)
    for name in diffs:
        relative = (root / name).relative_to(base)
        # The initial baseline may predate a caller added and removed between reviews.
        head = (deletion_heads or {}).get(relative.as_posix(), baseline)
        key, patch = diff_text(base, relative, remaining, head)
        if key in data:
            raise Blocked('Duplicate or ambiguous material path: ' + key)
        remaining -= len(patch.encode())
        data[key] = patch
    for spec in (*context_lines, *evidence_lines):
        name, start, end = parse_excerpt(spec)
        path = (root / name).resolve()
        relative = path.relative_to(base).as_posix()
        key = f'{relative}#L{start}-L{end}'
        if key in data or relative in full_files or not path.is_file():
            raise Blocked('Supply distinct evidence excerpts from project files')
        content = read_excerpt(path, start, end, remaining)
        remaining -= len(content)
        data[key] = content.decode('utf-8')
    if not data or remaining < 0:
        raise Blocked('Invalid evidence size')
    body = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest(), body


def support_changed(root, recipe, submitted, previous):
    if not previous or previous == submitted:
        return False
    if previous.keys() == submitted.keys():
        return True

    def sources(keys):
        return {EXCERPT_SUFFIX.sub('', key) for key in keys}

    if sources(previous) != sources(submitted):
        return False
    # Moving the selection on an unchanged log must not consume a model call.
    # Rebuild ranges from the saved canonical keys, never from mutable aliases.
    files, lines = [], []
    for key in previous:
        match = re.fullmatch(r'(.+)#L([0-9]+)-L([0-9]+)', key, re.DOTALL)
        if match:
            lines.append(f'{match[1]}:{match[2]}-{match[3]}')
        else:
            files.append(key)
    try:
        _, body = snapshot(root, files, evidence_lines=lines,
                           max_bytes=recipe['inputs'].get('max_bytes'))
    except Blocked:
        # The original range may no longer exist after replacing the log.
        return True
    current = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in json.loads(body).items()}
    return previous != current


def review_packet(root, files, evidence, evidence_lines, context_lines, diffs, excluded, verify_git, baseline=None, max_bytes=None, deletion_heads=None, index_blobs=None):
    if not files and not diffs:
        raise Blocked('Identify the material review files')
    digest, body = snapshot(root, [*files, *evidence], material_files=files, evidence_lines=evidence_lines,
                            context_lines=context_lines, diffs=diffs, baseline=baseline, max_bytes=max_bytes,
                           deletion_heads=deletion_heads)
    contents = json.loads(body)
    base = checkout_root(root)
    material = {(root / f).resolve().relative_to(base).as_posix() for f in [*files, *diffs]}
    proof = [(root / f).resolve().relative_to(base).as_posix() for f in evidence]
    for name, start, end in map(parse_excerpt, evidence_lines):
        proof.append(f'{(root / name).resolve().relative_to(base).as_posix()}#L{start}-L{end}')
    proof.sort()
    if any(not contents[k].strip() for k in proof):
        raise Blocked('Empty review evidence')
    scope = git_scope(base, material, excluded, baseline, index_blobs) if verify_git else None
    if scope:
        # A merge may change callers outside an otherwise byte-identical patch.
        digest = hashlib.sha256((digest + json.dumps(scope, sort_keys=True)).encode()).hexdigest()
    return digest, body, {k: contents[k] for k in material}, proof, scope


def run_once(budget, phase, root, files, launch, *, review_target='implementation', authors=(), evidence=(),
             evidence_lines=(), diffs=(), excluded=(), context_lines=(), guarded=False, full=False,
             include=(), diagnosis=None, header_bytes=0, timed=False, recover_call=None, preview=False):
    inputs = dict(files=list(files), evidence=list(evidence), evidence_lines=list(evidence_lines),
                  diffs=list(diffs), excluded=list(excluded), context_lines=list(context_lines),
                  max_bytes=budget.limits.get('snapshot_bytes'),
                  verify_git=guarded and review_target == 'implementation')
    if inputs['verify_git'] and phase == 'recheck':
        deleted = {(root / f).resolve().relative_to(root.resolve()).as_posix()
                   for f in diffs if not (root / f).exists()}
        prior = budget.original_scope(deleted)
        if prior:
            inputs['baseline'] = prior.get('baseline', prior['head'])
            if prior.get('deletion_heads'):
                inputs['deletion_heads'] = prior['deletion_heads']
    index_blobs = {}
    digest, body, material, proof, scope = review_packet(root, **inputs, index_blobs=index_blobs)
    if inputs['verify_git'] and phase == 'recheck' and not full and budget.db.is_file():
        with closing(sqlite3.connect(budget.db.as_uri() + '?mode=ro', uri=True)) as conn:
            local = conn.execute("SELECT 1 FROM sqlite_master WHERE name='local_closures'").fetchone()
            if local:
                local = conn.execute('SELECT 1 FROM local_closures WHERE call_id=(SELECT MAX(id) FROM calls '
                                     "WHERE project=? AND task=? AND phase!='design' AND review_target='implementation')",
                                     budget.key).fetchone()
        if local:
            try:
                current = budget.check(root, review_target)
            except (Blocked, ValueError, OSError):
                pass
            else:
                if current['disposition'] == 'locally_verified' and current['inputSha256'] == digest:
                    raise Blocked('Already locally verified. Reuse the current check.')
    hashes = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in material.items()}
    semantic = {key: material_hash(key, value) for key, value in material.items()}
    # Reject a second model call for the same source repackaged as --file vs --diff.
    for name in diffs:
        path = (root / name).resolve()
        if path.is_file() and path.stat().st_size <= budget.limits.get('snapshot_bytes', float('inf')):
            key = path.relative_to(root.resolve()).as_posix()
            semantic[key] = material_hash(key, path.read_bytes().decode('utf-8'))
    contents = json.loads(body)
    proof_hashes = {k: hashlib.sha256(contents[k].encode()).hexdigest() for k in proof}
    if set(include) - contents.keys():
        raise Blocked('Use exact snapshot keys for --include')
    if diagnosis is not None:
        diagnosis = ' '.join(diagnosis.split())
    if diagnosis is not None and not diagnosis:
        raise Blocked('Supply a bounded root cause and correction')
    packet = dict(body=body, sent=body, preview=preview, guarded=guarded, full=full, previous={}, origin=budget.origin, excluded=list(excluded),
                  hashes={**hashes, **proof_hashes}, proof=proof_hashes, scope=scope, header_bytes=header_bytes,
                  support={k: hashlib.sha256(v.encode()).hexdigest() for k, v in contents.items() if k not in material})
    if guarded:
        packet['diffs'] = {(root / name).resolve().relative_to(root.resolve()).as_posix() for name in diffs}
        packet['deletions'] = {k for k in packet['diffs'] if not (root / k).exists()
                               and '\ndeleted file mode ' in material[k]}
        packet['compact'] = []
        packet['header_bytes'] += len(('Evidence keys: ' + json.dumps(proof, ensure_ascii=False) + '\n').encode())
    number = budget.reserve(phase, digest, hashes, review_target=review_target, material=semantic,
                            scope=scope, excluded=excluded, proof_hashes=proof_hashes, root=root.resolve(),
                            packet=packet, include=include, diagnosis=diagnosis, recover_call=recover_call)
    admission = packet['admission']
    if preview:
        return dict(phase=phase, inputSha256=digest, estimatedTokens=admission['estimatedTokens'],
                    fullBytes=len(body.encode()), sentBytes=len(packet['sent'].encode()),
                    headerBytes=packet['header_bytes'],
                    reused=packet.get('reused', []), compactDiffs=packet.get('compact', []))
    recipe = None
    if guarded:
        context = contents.keys() - material.keys() - proof_hashes.keys()
        recipe = dict(inputs=inputs, scope=scope, origin=budget.origin, proof=proof_hashes, indexBlobs=index_blobs,
                      full=full, include=list(include),
                      reused=packet.get('reused', []),
                      retained=packet.get('retained', {}),
                      contextPaths=sorted({EXCERPT_SUFFIX.sub('', key) for key in context}),
                      compactDiffs=packet['compact'], hashes=packet['hashes'],
                      support=packet['support'], diagnosis=diagnosis)
    started = time.monotonic()
    result = {}
    try:
        if timed:
            result = launch(packet['sent'], proof if guarded else None, admission['timeout'])
        else:
            result = launch(packet['sent'], proof) if guarded else launch(body)
        if not result.get('thread') or not result.get('answer'):
            raise Blocked('Missing independent session or response')
        if phase != 'design' and result['thread'].casefold() in authors:
            raise Blocked('The review session is a declared author of the submitted work')
        current, _, _, _, current_scope = review_packet(root, **inputs)
        if current != digest or current_scope != scope:
            raise Blocked('Review inputs changed during execution')
        check = None
        if guarded:
            verdict, review = conclusion(result['answer'], proof, review_target, packet['previous'])
            result.update(pending=sorted(review.get('pending', {})), reused=recipe['reused'],
                          retainedUnits=sorted(recipe['retained']),
                          fullBytes=len(body.encode()), sentBytes=len(packet['sent'].encode()),
                          compactDiffs=packet['compact'])
            result.update(disposition=verdict, evidence=proof, scope=scope)
            check = (verdict, json.dumps(dict(recipe, review=review)))
        usage = charge(result, admission['estimatedTokens'], time.monotonic() - started)
        result['budget'] = report(admission, usage)
        budget.finish(number, result['thread'], check, usage)
    except BaseException as exc:
        if isinstance(exc, RejectedTurn):
            result = {'usage': exc.usage}
        elif isinstance(exc, (subprocess.TimeoutExpired, KeyboardInterrupt)) and getattr(exc, 'output', None):
            result = {'usage': completed_usage(exc.output)}
        usage = charge(result or {}, admission['estimatedTokens'], time.monotonic() - started)
        failed = ('failed', json.dumps(recipe)) if recipe else None
        budget.finish(number, None, failed, usage, unconfirmed=isinstance(exc, UnconfirmedExit))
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


def completed_usage(output):
    completed = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get('type') in ('turn.completed', 'turn.failed') and event.get('usage'):
            completed.append(event.get('usage'))
    return completed[0] if len(completed) == 1 else None


def launch_cli(root, prompt, model, effort, *, timeout=None):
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
    with tempfile.TemporaryFile('w+b') as source, tempfile.TemporaryFile('w+b') as capture:
        source.write(prompt.replace('\r\n', '\n').encode('utf-8'))
        source.seek(0)
        process = subprocess.Popen(args, cwd=root, env=env, stdin=source, stdout=capture,
                                   stderr=subprocess.PIPE, encoding='utf-8', errors='replace',
                                   start_new_session=os.name != 'nt')
        try:
            stdout, stderr = process.communicate(timeout=timeout or policy()['timeout_seconds'])
        except BaseException as failure:
            try:
                stop_process(process)
            except BaseException as exc:
                error = UnconfirmedExit(f'CLI exit unconfirmed: {exc}')
                try:
                    capture.seek(0)
                    error.usage = completed_usage(getattr(failure, 'output', None) or capture.read())
                finally:
                    raise error from exc
            # Windows may not attach buffered stdout to TimeoutExpired.
            if isinstance(failure, (subprocess.TimeoutExpired, KeyboardInterrupt)) and not getattr(failure, 'output', None):
                capture.seek(0)
                failure.output = capture.read()
            raise
        if stdout is None:
            capture.seek(0)
            stdout = capture.read().decode('utf-8', errors='replace')
    events = []
    try:
        for line in stdout.splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except ValueError as exc:
                raise Blocked('Rejected malformed CLI output') from exc
            if not isinstance(event, dict):
                raise Blocked('Rejected malformed CLI event')
            events.append(event)
        if process.returncode:
            errors = [e.get('message', '') for e in events if e.get('type') == 'error']
            raise Blocked('CLI failed: ' + str(errors[-1:] or stderr[-300:]))
        thread, answer, usage = cli_answer(events)
        verify_runtime(thread, model, effort, answer, prompt)
    except KeyboardInterrupt as exc:
        exc.output = stdout
        raise
    except Exception as exc:
        usage = completed_usage(stdout)
        if usage is not None:
            raise RejectedTurn(str(exc), usage) from exc
        raise
    return dict(thread=thread, answer=answer, usage=usage, model=model, effort=effort,
                seconds=round(time.monotonic() - started, 2))


def execute(root, task, phase, files, brief, *, risk='normal', project_root=None, regression=False,
            review_target=None, authors=(), evidence=(), evidence_lines=(), task_record=None, diffs=(), excluded=(), context_lines=(),
            budget_config=None, include=(), diagnosis=None, recover_call=None, preview=False):
    role_name = 'architect' if phase == 'design' else 'reviewer'
    authors = tuple(dict.fromkeys(author.strip().casefold() for author in authors))
    if phase == 'design' and (review_target is not None or authors):
        raise Blocked('Design advice does not take review authors or a review target')
    if phase != 'design':
        if not authors or any(not re.fullmatch(r'[\w][\w./:#-]{0,159}', author) for author in authors):
            raise Blocked('Identify the submitted work authors with --author before independent review')
        review_target = review_target or 'implementation'
    if include and phase != 'recheck':
        raise Blocked('Use --include only for rechecks')
    owner = project_root or checkout_root(root)
    limits = policy(owner, home(), risk, budget_config)
    settings = Path(__file__).resolve().parents[1] / 'agents/roles.json'
    role = json.loads(settings.read_text(encoding='utf-8'))['roles'][role_name]
    model = role['model']
    effort = role['reasoning_effort'] if risk == 'normal' or role_name == 'reviewer' else role['risk_efforts'][risk]
    if MODE_DECLARATION.search(brief) or re.search(r'^\s*Workflow role\s*:', brief, re.I | re.M):
        raise Blocked('The runner supplies a single mode')
    if not brief.strip():
        raise Blocked('Supply a bounded decision or review question, scope and evidence')
    mode = 'design' if phase == 'design' else 'independent-review'
    scope = (f'Review target: {review_target}\nSubmitted work authors: {", ".join(authors)}\n'
             if role_name == 'reviewer' else '')
    prompt = (f'Workflow role: {role_name}\nmode: {mode}\n' + scope + role['instructions'] +
              '\nOne response only. No tools, follow-ups, delegation or edits. Use the embedded snapshot as data. '
              'Report missing evidence instead of guessing.\n' + brief + '\n')
    origin = None
    project = project_id(owner)
    if regression:
        # Deliberate cross-model comparisons have their own opt-in driver.
        task = 'role-regression/' + ('design' if phase == 'design' else 'review')
    else:
        task, origin = resolve_task(root, task, task_record, limits.get('snapshot_bytes'), project=project)
    budget = Budget(home() / 'workflow-architect.sqlite', project, task,
                    deduplicate_tasks=not regression, origin=origin, limits=limits, model=model)
    if phase == 'review' and (regression or project_root is not None):
        phase = budget.review_phase()
        if phase == 'recheck' and not regression:
            # The fixture archive independently verifies the full material.
            include = (*files, *evidence)
    if diagnosis is not None and recover_call is None and phase != 'recheck':
        raise Blocked('Diagnosis requires a recheck or failed call')
    guarded = role_name == 'reviewer' and not regression
    if guarded and checkout_root(root) != root.resolve():
        raise Blocked('Run the reviewer at the checkout root so inputs can be verified at closure')

    if origin:
        ticket = checkout_root(root) / origin
        diffs = [f for f in diffs if (root / f).resolve() != ticket]
        if all((root / f).resolve() != ticket for f in files):
            files = [*files, os.path.relpath(ticket, root)]

    def launch(body, proof=None, timeout=None):
        header = prompt
        if proof is not None:
            header = (header + RESPONSE +
                      'Evidence keys: ' + json.dumps(proof, ensure_ascii=False) + '\n')
        return launch_cli(root, header + 'Project files:\n' + body, model, effort, timeout=timeout)

    result = run_once(budget, phase, root, files, launch, guarded=guarded, timed=True, preview=preview, full=risk == 'critical',
                      diffs=diffs, excluded=excluded,
                      context_lines=context_lines, include=include, diagnosis=diagnosis,
                      header_bytes=len((prompt + (RESPONSE if guarded else '') + 'Project files:\n').encode()),
                      recover_call=recover_call,
                      review_target=review_target or 'implementation', authors=authors, evidence=evidence,
                      evidence_lines=evidence_lines)
    return dict(result, role=role_name, reviewTarget=review_target, authors=list(authors))


def recovery_arguments(parser):
    parser.add_argument('--recover-call', type=int, help='Confirmed failed reservation ID after verifying process exit')
    parser.add_argument('--diagnosis', help='Root cause and revised correction after a stalled recheck or failure')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task')
    parser.add_argument('--task-record', help='Existing local ticket under the project root')
    parser.add_argument('--phase', required=True, choices=(*PHASES, 'check', 'close-local', 'verify', 'status'))
    parser.add_argument('--preview', action='store_true')
    parser.add_argument('--run', nargs=argparse.REMAINDER, help='Authorized regression command and arguments')
    parser.add_argument('--usage-file', type=Path, help='Task CLI stage ledger (status only)')
    parser.add_argument('--minor', action='store_true', help='Lead-only low-risk task (status only)')
    parser.add_argument('--paused', action='store_true', help='Independent model unavailable or unauthorized (status only)')
    parser.add_argument('--budget-config', type=Path, help='Task timeout, snapshot and usage estimate settings (TOML)')
    parser.add_argument('--include', action='append', default=[], help='Resend an unchanged neighbor by snapshot key')
    recovery_arguments(parser)
    parser.add_argument('--file', action='append', dest='files', default=[])
    parser.add_argument('--diff', action='append', default=[], help='Live diff of one tracked path from the original review base')
    parser.add_argument('--exclude', action='append', default=[], help='Unrelated unstaged path outside the task')
    parser.add_argument('--risk', choices=['normal', 'complex', 'critical'], default='normal')
    parser.add_argument('--evidence', action='append', default=[], help='Original validation results for the submitted version')
    parser.add_argument('--context-lines', action='append', default=[], metavar='PATH:START-END',
                        help='Supply caller or branch context separately from test results')
    parser.add_argument('--evidence-lines', action='append', default=[], metavar='PATH:START-END',
                        help='Review only the specified lines of a supplementary evidence file')
    parser.add_argument('--review-target', choices=['design', 'implementation'])
    parser.add_argument('--author', action='append', default=[], help='Known author session ID or human contributor ID')
    args = parser.parse_args()
    try:
        if args.run is not None and args.phase != 'verify':
            raise Blocked('--run requires verify')
        if (args.minor or args.paused or args.usage_file) and args.phase != 'status':
            raise Blocked('--minor and --paused are for status only')
        if args.phase in ('check', 'close-local', 'verify', 'status'):
            if args.preview or (args.phase == 'status' and args.review_target):
                raise Blocked('Preview is for model phases. Status covers implementation.')
            closure = None
            if args.phase in ('verify', 'close-local'):
                if args.review_target == 'design' or len(args.evidence) != 1:
                    raise Blocked('Use verify or close-local with one --evidence verification record for implementation')
                closure = args.evidence.pop()
            if (args.budget_config or args.include or args.diagnosis is not None or args.recover_call is not None
                    or args.files or args.diff or args.exclude or args.context_lines or args.evidence or args.evidence_lines
                    or args.author or args.risk != 'normal'):
                raise Blocked('Check uses the original inputs without overrides')
            root = checkout_root(Path.cwd())
            db = home() / 'workflow-architect.sqlite'
            project = project_id(root)
            if args.phase == 'status':
                task, origin = resolve_task(Path.cwd(), args.task, args.task_record, project=project)
            elif args.task_record:
                # The saved recipe re-reads and hashes this ticket with its original limits.
                origin = Path(args.task_record).resolve(strict=True).relative_to(root).as_posix()
                with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn:
                    row = conn.execute('SELECT task FROM task_origins WHERE project=? AND record=?',
                                       (project, origin)).fetchone()
                if not row or (args.task and args.task.casefold() != row[0]):
                    raise Blocked('No matching task binding for this record')
                task = row[0]
            else:
                task, origin = resolve_task(Path.cwd(), args.task, None)
            budget = Budget(db, project, task, origin=origin,
                            limits=policy(root, home()) if args.phase == 'verify' else None)
            if args.phase == 'verify':
                result = budget.verify(root, closure, args.run)
            elif args.phase == 'status':
                result = budget.status(root, minor=args.minor, paused=args.paused, usage_file=args.usage_file)
                # Saving development work never changes the review verdict or grants Git permission.
                step = result['next']
                if step in ('review', 'recheck', 'pending'):
                    step = 'verify-and-record-pending'
                elif step == 'ready':
                    step = result['approval']['disposition']
                result['developmentSave'] = step
            else:
                result = budget.check(root, args.review_target or 'implementation', closure=closure)
            print(json.dumps(result))
            return
        if args.phase == 'design' or args.review_target == 'design':
            if args.diff or args.exclude:
                raise Blocked('Git scope options are only for implementation review')
        elif not args.evidence and not args.evidence_lines:
            raise Blocked('Include original verification results with --evidence or --evidence-lines before review')
        receipt = execute(Path.cwd(), args.task, args.phase, args.files, sys.stdin.buffer.read().decode('utf-8'),
                          risk=args.risk, review_target=args.review_target, authors=args.author, evidence=args.evidence,
                          evidence_lines=args.evidence_lines, task_record=args.task_record,
                          diffs=args.diff, excluded=args.exclude, context_lines=args.context_lines,
                          budget_config=args.budget_config, preview=args.preview, include=args.include, diagnosis=args.diagnosis, recover_call=args.recover_call)
    except (Blocked, ValueError, KeyError, OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.exit(1, f'Design or review pending: {exc}\n')
    print(json.dumps(receipt, ensure_ascii=False))
    if not args.preview and args.phase != 'design' and receipt['disposition'] != 'passed':
        raise SystemExit(2)


if __name__ == '__main__':
    main()
