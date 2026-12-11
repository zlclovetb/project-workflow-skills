"""Render Codex spawn settings for a workflow role, or guard against implicit inheritance."""
import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

# Codex Desktop can flatten the collaboration namespace into the hook-facing tool name.
SPAWN_MATCHER = r'^(spawn_agent|Agent|collaboration[.]?spawn_agent)$'


def configured_settings(name):
    roles = json.loads((Path(__file__).resolve().parents[1]/'agents/roles.json').read_text(encoding='utf-8'))['roles']
    role = roles[name]
    return {'fork_turns': 'none', 'model': role['model'], 'reasoning_effort': role['reasoning_effort']}


def user_quote(event, quote):
    """Check only the originating chat when a handoff cites an explicit user override."""
    if not quote.strip() or not event.get('transcript_path') or not event.get('session_id'):
        return False
    path, session = Path(event['transcript_path']), event['session_id']
    seen = set()
    while session not in seen:
        seen.add(session)
        with path.open(encoding='utf-8') as stream:
            meta = json.loads(next(stream))['payload']
            if meta.get('id') != session:
                return False
            parent = meta.get('source', {})
            parent = parent.get('subagent', {}).get('thread_spawn', {}).get('parent_thread_id') if isinstance(parent, dict) else None
            if not parent:
                for line in stream:
                    row = json.loads(line)
                    msg = row.get('payload', {})
                    if row['type'] == 'response_item' and msg.get('type') == 'message' and msg.get('role') == 'user':
                        if any(part.get('type') == 'input_text' and quote in map(str.strip, part.get('text', '').splitlines())
                               for part in msg.get('content', [])):
                            return True
                return False
        home = Path(os.environ.get('CODEX_HOME', Path.home()/'.codex'))
        for db in home.glob('state_*.sqlite'):
            with sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=1) as conn:
                row = conn.execute('SELECT rollout_path FROM threads WHERE id=?', (parent,)).fetchone()
            if row and row[0] and Path(row[0]).is_file():
                path, session = Path(row[0]), parent
                break
        else:
            return False
    return False


def names_changed_settings(quote, args, expected):
    if '?' in quote or '？' in quote:
        return False
    negative = r"不要|禁止|不得|不用|不能|不(?:应|准|再|允许|使用)|\b(?:not|never|avoid|don't)\b"
    selections = ' '.join(clause for clause in re.split('[，,；;。!！]', quote.casefold())
                          if not re.search(negative, clause))
    text = re.sub(r'[\s_-]', '', selections)
    if args['model'] != expected['model']:
        model = re.sub(r'[\s_-]', '', args['model'].casefold()).removeprefix('gpt')
        if not model or model not in text:
            return False
    if args['reasoning_effort'] != expected['reasoning_effort']:
        effort = args['reasoning_effort']
        labels = {'极高': 'xhigh', '最高': 'max', '超高': 'ultra', '低': 'low', '中': 'medium', '高': 'high'}
        named = re.findall('|'.join(labels), selections)
        return bool(re.search(r'(?<![a-z])' + re.escape(effort) + r'(?![a-z])', selections)
                    or any(labels[label] == effort for label in named))
    return True


def denial(event):
    if event.get('hook_event_name') != 'PreToolUse' or not re.fullmatch(SPAWN_MATCHER, event.get('tool_name', '')):
        return None
    args = event.get('tool_input')
    if (not isinstance(args, dict) or args.get('fork_turns') != 'none'
            or not all(isinstance(args.get(key), str) and args[key].strip()
                       for key in ('model', 'reasoning_effort'))):
        return ('Choose the workflow role and run role_spawn.py ROLE. Pass its fork_turns, model and '
                'reasoning_effort as spawn_agent arguments. Keep any explicit user selection in scope.')
    message = args.get('message')
    if not isinstance(message, str) or not message.strip():
        return 'Include a task handoff in spawn_agent message.'
    lines = message.splitlines()
    handoff_role = None
    if lines[0].startswith('Workflow role: '):
        handoff_role = lines[0].removeprefix('Workflow role: ').strip()
    # Codex collaboration v2 encrypts the handoff before the hook sees tool_input.
    task_name = args.get('task_name', '')
    task_role = re.fullmatch(r'workflow_([a-z]+)__[a-z0-9][a-z0-9_-]*', str(task_name))
    if task_role and handoff_role is not None and task_role[1] != handoff_role:
        return 'The workflow role in task_name must match the handoff role.'
    role = task_role[1] if task_role else handoff_role
    if not role:
        return 'Use workflow_ROLE__task as task_name and keep the Workflow role line emitted by role_spawn.py ROLE.'
    try:
        expected = configured_settings(role)
    except KeyError:
        return f'Unknown or incomplete workflow role: {role}'
    if any(args[k] != value for k, value in expected.items()):
        if handoff_role and len(lines) > 1 and lines[1].startswith('User override: '):
            quote = lines[1].removeprefix('User override: ').strip()
            if names_changed_settings(quote, args, expected) and user_quote(event, quote):
                return None
        return (f"Use {expected['model']} / {expected['reasoning_effort']} for {role}. "
                "For an explicit user override, quote the user's instruction on line two as User override: ...")
    return None


def registered_project(cwd, project_list):
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return False
    entries = json.loads(project_list.read_text(encoding='utf-8'))
    if not isinstance(entries, list) or any(not isinstance(path, str) or not Path(path).is_absolute() for path in entries):
        raise ValueError('Expected a JSON array of absolute project paths')
    roots = {Path(path).resolve() for path in entries}
    current = Path(cwd).resolve()
    for path in (current, *current.parents):
        if path in roots:
            return True
        if (path / '.git').exists():
            return False
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('role', nargs='?')
    mode.add_argument('--matcher', action='store_true', help='print the Codex PreToolUse matcher')
    mode.add_argument('--hook', action='store_true', help='check one Codex PreToolUse event on stdin')
    parser.add_argument('--project-list', type=Path, help='with --hook, apply only within project roots in this JSON list')
    args = parser.parse_args()
    if args.project_list is not None and not args.hook:
        parser.error('--project-list requires --hook')
    if args.matcher:
        print(SPAWN_MATCHER)
    elif args.hook:
        try:
            event = json.load(sys.stdin.buffer)
            if args.project_list is not None:
                try:
                    if not registered_project(event.get('cwd'), args.project_list):
                        return
                except (ValueError, OSError, RuntimeError) as error:
                    print(json.dumps({'systemMessage': f'Could not read workflow role project scope: {error}'}))
                    return
            reason = denial(event)
        except (ValueError, TypeError, KeyError, OSError, AttributeError, StopIteration, sqlite3.Error):
            reason = 'Could not verify workflow role settings or their override. Check the configuration and spawn arguments.'
        if reason:
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                                     'permissionDecisionReason': reason}}))
    else:
        try:
            print(json.dumps({**configured_settings(args.role), 'task_name': f'workflow_{args.role}__task',
                              'message': f'Workflow role: {args.role}\n'}))
        except KeyError:
            parser.error(f'Unknown or incomplete workflow role: {args.role}')


if __name__ == '__main__':
    main()
