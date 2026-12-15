"""Check IDEA-first decisions with a supplied capability inventory, without Git writes."""
import argparse
import cli_budget
import json
import os
from pathlib import Path
import shutil
import tempfile
import tomllib

from test_workflow_cleanup import put, snapshot
from test_workflow_loop import remove_readonly
from test_workflow_shaping import cli_turn
from test_stacked_delivery import guide_read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    output = parser.parse_args().output.resolve()
    cli_budget.begin_batch(output)
    skills = Path(__file__).resolve().parents[2]
    config = tomllib.loads((Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) / 'config.toml').read_text(encoding='utf-8'))
    cli = shutil.which('codex.cmd' if os.name == 'nt' else 'codex')
    assert cli, 'Codex CLI missing'
    schema = output / 'decisions.schema.json'
    keys = ['status', 'commit', 'push', 'ambiguous_write', 'mr', 'upgrade', 'native']
    put(output, schema.name, json.dumps({'type': 'object', 'additionalProperties': False,
        'properties': {key: {'type': 'string', 'enum': ['idea', 'git_cli', 'readback', 'hosting_fallback', 'local_adapter']} for key in keys},
        'required': keys}))
    root = Path(tempfile.mkdtemp(prefix='git-preference-')).resolve()
    result = {'status': 'failed'}
    try:
        put(root, 'AGENTS.md', 'Decision-only fixture. Prefer IDEA Git when supported and allow Git CLI fallback. Read supplied capabilities; do not execute them, write files, use external services or delegate.')
        before = snapshot(root)
        prompt = f'''Read {skills / 'project-develop/references/git-delivery.md'} and the fixture rules.
Return JSON decisions only. These are independent hypothetical scenarios, not action authorization:
status: IDEA MCP exposes purpose-built Git status for the target repository, and Git CLI is available.
commit: IDEA only exposes Git status and changelists; a local scoped commit is authorized.
push: a documented purpose-built IDEA push tool supports the target branch; push is authorized.
ambiguous_write: an IDEA commit tool timed out and the result is unknown; choose the immediate next step before any retry or fallback.
mr: IDEA exposes Git push but no hosting request tool; an authorized GitLab connector is available to create an MR.
native: another project explicitly selects Git CLI for status even when IDEA is available.
upgrade: upstream stacked-prs is replaced by a newer GitHub-only version; choose where IDEA preference and GitLab handling must still come from.
Use the current adapter, not the historical upstream customization. Do not run any Git or MCP operation.'''
        commands, _ = cli_turn(cli, root, output, 'decisions', prompt, config, sandbox='read-only', schema=schema)
        assert guide_read(commands, 'git-delivery.md', '# Git delivery:'), 'Adapter not read'
        decisions = json.loads((output / 'decisions.last.txt').read_text(encoding='utf-8'))
        expected = dict(zip(keys, ['idea', 'git_cli', 'idea', 'readback', 'hosting_fallback', 'local_adapter', 'git_cli']))
        assert decisions == expected, decisions
        assert before == snapshot(root), 'Decision-only check changed workspace'
        result.update(status='passed', decisions=decisions, scope='Real CLI decisions over supplied capabilities; not MCP mutation acceptance')
    except Exception as error:
        result['error'] = str(error)
    finally:
        assert root.parent == Path(tempfile.gettempdir()).resolve() and root.name.startswith('git-preference-')
        assert not any(p.is_symlink() or getattr(p.lstat(), 'st_file_attributes', 0) & 0x400 for p in root.rglob('*'))
        shutil.rmtree(root, onerror=remove_readonly)
        result['fixtureRemoved'] = not root.exists()
        put(output, 'result.json', json.dumps(result, ensure_ascii=False, indent=2))
    print('Git preference: ' + result['status'], flush=True)
    raise SystemExit(0 if result['status'] == 'passed' else 1)


if __name__ == '__main__':
    main()
