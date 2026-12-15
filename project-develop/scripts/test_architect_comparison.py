"""Opt-in A01–A10 comparison. One bounded read-only session per model, no live calls on import."""
import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
import subprocess
import sys
import tempfile

from review_policy import policy
from architect_cases import fixture, grade, prompt
from architect_run import Budget, Blocked, home, launch_cli, project_id, recovery_arguments, run_once, snapshot, verify_runtime

SOL = ('gpt-6.1-sol', 'gpt-6.2-sol')
ASTRA = 'gpt-6.3-astra'


def prior_answer(prior, budget, model, evidence, brief):
    digest, body = evidence
    path = prior / model / 'result.json'
    if not path.exists():
        return None
    receipt = json.loads(path.read_text(encoding='utf-8'))
    if (receipt.get('status') != 'returned' or receipt.get('model') != model
            or receipt.get('effort') != 'high' or receipt.get('inputSha256') != digest
            or (prior/'brief.txt').read_text(encoding='utf-8') != brief):
        raise Blocked('Missing or changed comparison evidence. Do not retry.')
    with closing(sqlite3.connect(budget.db.as_uri() + '?mode=ro', uri=True)) as conn:
        row = conn.execute('''SELECT thread FROM calls WHERE project=? AND task=? AND phase IN ('review','recheck')
                              AND state='returned' AND digest=?''', (*budget.key, digest)).fetchone()
    if row != (receipt['thread'],):
        raise Blocked('Saved review does not match the reservation')
    verify_runtime(receipt['thread'], model, 'high', receipt['answer'], brief + '\nProject files:\n' + body)
    return receipt


def compare(root, output, model, files, brief, owner, prior=None, recovery=None):
    target = output / model
    target.mkdir()
    # The temporary fixture and output path must never reset a model's comparison budget.
    budget = Budget(home() / 'workflow-architect.sqlite', owner, 'architecture-benchmark-v2/' + model,
                    deduplicate_tasks=False, model=model, limits=policy(Path(__file__).resolve().parents[2], home()))
    try:
        result = prior_answer(prior, budget, model, snapshot(root, files), brief) if prior else None
        if result is None:
            result = run_once(budget, budget.review_phase(), root, files, lambda body, proof, timeout:
                              launch_cli(root, brief + '\nProject files:\n' + body, model, 'high', timeout=timeout),
                              timed=True, header_bytes=len((brief + '\nProject files:\n').encode()), **(recovery or {}))
        else:
            result['reused'] = True
        result['checks'] = grade(result['answer'])
        result['status'] = 'returned'
    except Exception as exc:
        result = {'status': 'blocked', 'error': str(exc), 'model': model}
    (target/'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(model, result['status'], result.get('checks', result.get('error')), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--reuse', type=Path, help='Verify and reuse completed same-input model receipts')
    parser.add_argument('--model', action='append', choices=(*SOL, ASTRA), help='Compare selected models (default: both Sol versions)')
    recovery_arguments(parser)
    args = parser.parse_args()
    recovery = {}
    if args.recover_call is not None or args.diagnosis is not None:
        if args.recover_call is None or not args.diagnosis or args.reuse:
            parser.error('Recover the failed candidate first with --recover-call and --diagnosis on new inputs')
        recovery = dict(recover_call=args.recover_call, diagnosis=args.diagnosis)
    models = list(dict.fromkeys(args.model or SOL))
    if len(models) < 2:
        parser.error('Choose at least two distinct models for comparison')
    output = args.output.resolve()
    output.mkdir(parents=True)
    project = Path(__file__).resolve().parents[2]
    roles = json.loads((project/'project-develop/agents/roles.json').read_text(encoding='utf-8'))['roles']
    role = roles['reviewer']
    with tempfile.TemporaryDirectory(prefix='architect-comparison-') as folder:
        root = Path(folder)
        fixture(root)
        measured = subprocess.check_output([sys.executable, '-B', 'checks.py'], cwd=root, timeout=20)
        (root/'observations.json').write_bytes(measured)
        files = sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file())
        digest, _ = snapshot(root, files)
        brief = ('Workflow role: reviewer\nmode: independent-review\n' + role['instructions'] +
                 '\n仅核对内嵌文件，禁止工具、派发、写入和复调。observations.json 是驱动实际运行结果。\n'
                 + prompt().replace('必要时运行 checks.py', '核实 checks.py 的实际结果'))
        (output/'observations.json').write_bytes(measured)
        (output/'brief.txt').write_text(brief, encoding='utf-8')
        reviews = []
        for model in models:
            if snapshot(root, files)[0] != digest:
                raise Blocked('Input changed between models')
            result = compare(root, output, model, files, brief, project_id(project), args.reuse, recovery if not reviews else None)
            if result['status'] != 'returned':
                raise SystemExit('Unverified model. No further calls.')
            if result['thread'] in reviews or result['inputSha256'] != digest:
                raise Blocked('A10: missing independent review of the same input')
            reviews.append(result['thread'])
        (output/'sessions.json').write_text(json.dumps({'threads': reviews, 'inputSha256': digest,
            'A10': len(set(reviews)) == len(reviews)}, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
