"""Usage ledger for opt-in, ordinary CLI regression turns (including parallel cases)."""
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from architect_run import home, stop_process
from review_policy import Blocked, charge, estimate_tokens, policy, usage_spike


_lock = threading.Lock()
_batch = None
LEDGER = 'cli-budget.json'
CLAIM = 'cli-continuation.json'
ORIGIN = 'cli-resumed-from.json'


def require_claim(checkpoint, predecessor):
    try:
        claim = json.loads((predecessor / CLAIM).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        claim = None
    if not isinstance(claim, dict) or claim.get('output') != str(checkpoint):
        raise Blocked('No matching continuation claim. Inspect cli-continuation.json in the predecessor.')


def checkpoint_origin(checkpoint, has_ledger):
    origin = checkpoint / ORIGIN
    if origin.exists():
        data = json.loads(origin.read_text(encoding='utf-8'))
        return Path(data['predecessor']), data['inherited']
    # The loop recorded resume origins before the ledger tracked them.
    receipt = checkpoint / 'result.json'
    if receipt.exists():
        result = json.loads(receipt.read_text(encoding='utf-8'))
        if isinstance(result, dict) and isinstance(result.get('resumedFrom'), str):
            predecessor = Path(result['resumedFrom']).parent
            if has_ledger or (predecessor / CLAIM).exists() or (predecessor / LEDGER).exists():
                return predecessor, 0
    return None, 0


def select_cases(parser, args, choices):
    if bool(args.case) == args.all_cases:
        parser.error('Select --case or --all-cases explicitly for live CLI tests')
    return list(choices) if args.all_cases else list(dict.fromkeys(args.case))


def begin_batch(output, previous=None, diagnosis=None):
    """Each driver owns one new output directory. Continuations inherit prior charges."""
    global _batch
    output = output.resolve()
    output.mkdir(parents=True)
    if previous:
        previous = previous.resolve()
        ledger = previous / LEDGER
        has_ledger = ledger.exists()
        predecessor, inherited = checkpoint_origin(previous, has_ledger)
        if has_ledger:
            records = json.loads(ledger.read_text(encoding='utf-8'))
            if not isinstance(records, list) or not records or any(
                    not isinstance(row, dict) or not isinstance(row.get('stage'), str)
                    or any(type(row.get(k)) is not int or row[k] <= 0 for k in ('seconds', 'tokens'))
                    for row in records):
                raise Blocked('Invalid checkpoint usage ledger')
        if predecessor:
            require_claim(previous, predecessor)
            if not has_ledger or len(records) <= inherited:
                raise Blocked('Invalid checkpoint usage ledger for claimed continuation')
        if has_ledger:
            for row in records:
                if row.get('state') == 'returned' or (row.get('state') == 'reconciled' and row.get('diagnosis')):
                    continue
                if (row.get('state') != 'failed' or not row.get('terminalFailure')
                        or row.get('exited') is not True or not (diagnosis or '').strip()):
                    raise Blocked('Unsettled CLI turns in the checkpoint. Reconcile before resuming.')
                row.update(state='reconciled', diagnosis=diagnosis.strip())
        else:
            # Old loop archives only have per-turn event streams.
            records = []
            limits = policy(Path(__file__).resolve().parents[2], home(), 'regression')
            for path in previous.glob('*.jsonl'):
                turns = []
                read_turn(path, turns)
                turn, = turns
                tokens, seconds, estimate = charge(turn, limits['legacy_tokens'], limits['legacy_seconds'])
                records.append(dict(stage=path.name, tokens=tokens, seconds=seconds,
                                    estimated=estimate, state='returned'))
            if not records:
                raise Blocked('No original CLI usage records in the checkpoint')
        save(output / ORIGIN, {'predecessor': str(previous), 'inherited': len(records)})
        save(output / LEDGER, records)
    _batch = output


def events(path):
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def read_turn(path, completed, failures=None):
    # Retain any reported consumption even if the run cannot be accepted.
    failed = False
    for event in events(path):
        if event.get('type') == 'turn.completed':
            completed.append(event)
        elif event.get('type') == 'turn.failed':
            failed = True
            if failures is not None:
                failures.append(event)
    if failed or len(completed) != 1:
        raise Blocked(f'Expected one successful CLI turn in {path.name}. Check the recorded events.')


def save(path, records):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(records, indent=2), encoding='utf-8')
    temporary.replace(path)


def reserve(path, stage, prompt, model, limits):
    with _lock:
        has_ledger = path.exists()
        records = json.loads(path.read_text(encoding='utf-8')) if has_ledger else []
        if any(r['state'] == 'failed' for r in records):
            raise Blocked('Prior CLI turn failed. Reconcile the recorded run before further dispatch.')
        digest = hashlib.sha256(prompt.encode()).hexdigest()
        # A fixed prompt can resume after a diagnosed CLI configuration repair.
        config = home() / 'config.toml'
        config_hash = hashlib.sha256(config.read_bytes() if config.is_file() else b'').hexdigest()
        for prior in records:
            if prior['stage'] != stage or prior.get('digest') != digest:
                continue
            if (prior['state'] != 'reconciled' or not prior.get('diagnosis')
                    or not prior.get('terminalFailure') or prior.get('exited') is not True
                    or prior.get('configHash', config_hash) == config_hash):
                raise Blocked('Repeated CLI stage and input. Reuse the original evidence.')
        estimate = estimate_tokens(limits, len(prompt.encode()))
        duration = limits['timeout_seconds']
        origin = path.parent / ORIGIN
        if origin.exists():
            predecessor, inherited = checkpoint_origin(path.parent, has_ledger)
            if len(records) < inherited:
                raise Blocked('Invalid checkpoint usage ledger for continuation')
            if len(records) == inherited:
                # Claim only after the next stage qualifies, before any child can launch.
                try:
                    with (predecessor / CLAIM).open('x', encoding='utf-8') as claim:
                        json.dump({'output': str(path.parent), 'stage': stage}, claim)
                except FileExistsError:
                    raise Blocked('Checkpoint already continued. Inspect cli-continuation.json and use its output.') from None
            else:
                require_claim(path.parent, predecessor)
        records.append(dict(stage=stage, digest=digest, configHash=config_hash, model=model, state='running',
                            tokens=estimate, seconds=duration, estimated=True))
        save(path, records)
        return len(records) - 1, duration


def run_cli(command, root, env, prompt, stdout_path, stderr_path, model):
    """Reserve before spawning. Unknown outcomes remain charged and never auto-retry."""
    output = stdout_path.resolve().parent
    base = _batch if _batch and output.is_relative_to(_batch) else output
    path = base / LEDGER
    limits = policy(Path(__file__).resolve().parents[2], home(), 'regression')
    stage = stdout_path.resolve().relative_to(base).as_posix()
    index, duration = reserve(path, stage, prompt, model, limits)
    started = time.monotonic()
    returned = exited = False
    completed, failures = [], []
    terminal_failure = False
    try:
        # A Windows pipe write can block before communicate starts its timed wait.
        with (tempfile.TemporaryFile('w+b') as source, stdout_path.open('x', encoding='utf-8') as stdout,
              stderr_path.open('x', encoding='utf-8') as stderr):
            source.write(prompt.encode('utf-8'))
            source.seek(0)
            process = subprocess.Popen(command, cwd=root, env=env, stdin=source, stdout=stdout,
                                       stderr=stderr, text=True, encoding='utf-8', errors='replace',
                                       start_new_session=os.name != 'nt')
            try:
                process.communicate(timeout=duration)
                exited = True
            except BaseException:
                try:
                    stop_process(process)
                finally:
                    # A completion can reach disk before a process hangs on exit.
                    try:
                        read_turn(stdout_path, completed, failures)
                    except (OSError, ValueError, Blocked):
                        pass
                raise
        try:
            read_turn(stdout_path, completed, failures)
        except Blocked:
            terminal_failure = len(failures) == 1 and not completed
            raise
        if process.returncode:
            raise Blocked(f'CLI exit {process.returncode} for {stage}. Check the recorded events.')
        returned = True
        return process
    finally:
        with _lock:
            records = json.loads(path.read_text(encoding='utf-8'))
            row = records[index]
            usage = [charge(e, row['tokens'], 0) for e in completed or failures or [{}]]
            estimate = row['tokens']
            row.update(state='returned' if returned else 'failed', exited=exited, terminalFailure=terminal_failure,
                       tokens=sum(amount for amount, _, _ in usage),
                       seconds=max(1, math.ceil(time.monotonic() - started)),
                       estimated=any(estimated for _, _, estimated in usage))
            peak = max((r['tokens'] for r in records[:index] if not r.get('estimated', True)), default=0)
            row['usageSpike'] = usage_spike(row['tokens'], row['estimated'], peak, estimate)
            row['warning'] = row['usageSpike']
            save(path, records)
            if row['warning']:
                print(f'CLI usage spike at {stage}. Reuse completed evidence. See {path}', file=sys.stderr)
