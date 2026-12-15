"""Per-task usage accounting. No model calls or automatic retries here."""
import math
from pathlib import Path
import tomllib


class Blocked(RuntimeError):
    """Keep the gate pending until the reported condition is addressed."""


def policy(root=None, home=None, risk='normal', override=None):
    path = Path(__file__).resolve().parents[1] / 'agents/review-budget.toml'
    sections = tomllib.loads(path.read_bytes().decode('utf-8-sig'))
    if risk == 'defaults' or risk not in sections:
        raise Blocked('Unknown risk profile')
    values = {**sections['defaults'], **sections[risk]}
    keys = {'snapshot_bytes'}.union(*(group.keys() for group in sections.values()))
    sources = [base / 'workflow-budget.toml' for base in (home, root / '.codex' if root else None)
               if base and (base / 'workflow-budget.toml').exists()]
    if override:
        sources.append(Path(override))
    for source in sources:
        data = tomllib.loads(source.read_bytes().decode('utf-8-sig'))
        for name, group in data.items():
            if name not in sections or not isinstance(group, dict):
                raise Blocked(f'Unknown budget section in {source}: {name}')
            # Accept legacy files without restoring cumulative or model-specific caps.
            for retired in ('tokens', 'seconds', 'warning_percent', 'implementation_percent',
                            'astra_tokens', 'astra_seconds'):
                group.pop(retired, None)
            for key, value in group.items():
                if key not in keys or type(value) is not int or not 0 < value <= 2**31 - 1:
                    raise Blocked(f'Invalid budget in {source}: {key}')
        values.update(data.get('defaults', {}))
        values.update(data.get(risk, {}))
    return values


def charge(result, estimated, elapsed):
    usage = result.get('usage')
    if isinstance(usage, dict):
        incoming, outgoing = usage.get('input_tokens'), usage.get('output_tokens')
        if type(incoming) is int and incoming > 0 and type(outgoing) is int and outgoing >= 0:
            # Cached input is already part of input_tokens.
            return incoming + outgoing, math.ceil(elapsed), False
    return estimated, math.ceil(elapsed), True


def usage_spike(tokens, estimated, peak, prediction):
    return not estimated and peak > 0 and tokens > max(peak, prediction)


def balance(conn, key, limits):
    conn.execute("""CREATE TABLE IF NOT EXISTS review_usage(
        call_id INTEGER PRIMARY KEY, model TEXT NOT NULL, tokens INTEGER NOT NULL,
        seconds INTEGER NOT NULL, estimated INTEGER NOT NULL)""")
    rows = conn.execute("""SELECT calls.id,model,tokens,seconds,estimated FROM calls
        LEFT JOIN review_usage ON calls.id=review_usage.call_id
        WHERE project=? AND (task=? OR task GLOB ?)""", key).fetchall()
    tokens = seconds = estimates = peak = 0
    for call_id, prior, used, duration, estimated in rows:
        if prior is None:
            used, duration, estimated = limits['legacy_tokens'], limits['legacy_seconds'], 1
            # Freeze the estimate on first admission, without modifying historical calls.
            prior = 'legacy-unknown'
            conn.execute('INSERT INTO review_usage VALUES (?, ?, ?, ?, ?)',
                         (call_id, prior, used, duration, estimated))
        tokens += used
        seconds += duration
        estimates += estimated
        if not estimated:
            peak = max(peak, used)
    return dict(previousTokens=tokens, previousSeconds=seconds, previousEstimates=estimates,
                previousPeak=peak, availableTokens=None, availableSeconds=None, timeout=limits['timeout_seconds'])


def estimate_tokens(limits, prompt_bytes):
    return limits['overhead_tokens'] + math.ceil(prompt_bytes / 3)


def report(admission, usage):
    tokens, seconds, estimated = usage
    total = admission['previousTokens'] + tokens
    elapsed = admission['previousSeconds'] + seconds
    peak = admission['previousPeak']
    spike = usage_spike(tokens, estimated, peak, admission['estimatedTokens'])
    return dict(**admission, chargedTokens=tokens, estimated=estimated, totalTokens=total,
                totalSeconds=elapsed, warning=spike,
                usageSpike=spike, exhausted=False)
