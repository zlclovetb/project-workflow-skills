"""Read opt-in acceptance results without changing existing task documents.

Use one ``acceptance-results`` JSON fence in a ticket's Evidence section or
acceptance.md, or a whole JSON object for a machine tracker::

    {"spec":"spec.md","results":{"A1":{"status":"passed","evidence":"one.log"}}}

Paths are relative to the results file; evidence is one local regular file per
criterion. A ticket checks only its assigned IDs; final validation checks all
definitions. Hashes identify the bytes checked, not the truth of their contents.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys


class AcceptanceError(ValueError):
    def __init__(self, ids, message):
        self.ids = tuple(ids)
        super().__init__('/'.join(self.ids) + ': ' + message)


def local_path(base, value):
    """Resolve a local path, rejecting URLs, UNC shares and device paths."""
    if not isinstance(value, (str, os.PathLike)) or not str(value).strip():
        raise ValueError('Expected a local file path')
    value = os.fspath(value).replace('\\', '/')
    if (value.startswith('//') or str(base).replace('\\', '/').startswith('//') or
            re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', value) and
            not re.match(r'^[A-Za-z]:[\\/]', value)):
        raise ValueError('Remote or device path is not allowed: ' + value)
    path = Path(value)
    path = (Path(base) / path).resolve()
    if str(path).startswith(('//', '\\\\')):
        raise ValueError('Network path is not allowed: ' + str(path))
    return path


def _read(path):
    # Check before opening: opening a FIFO can block indefinitely.
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError('Expected a regular file: ' + str(path))
    return path.read_bytes()


def _plain(text):
    return re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text.replace('**', '').replace('`', ''))


def _markdown_parts(text):
    """Yield prose lines and complete, top-level fenced blocks in source order."""
    fence = None
    body = []
    for raw in text.splitlines():
        marker = re.match(r'^([ \t]*)(`{3,}|~{3,})(.*)$', raw)
        if fence is not None:
            if (marker and len(marker[1].expandtabs(4)) <= max(3, opening_indent)
                    and marker[2].startswith(fence) and not marker[3].strip()):
                yield language, '\n'.join(body)
                fence = None
                body.clear()
            else:
                body.append(raw)
        elif marker:
            fence, opening_indent = marker[2], len(marker[1].expandtabs(4))
            language = marker[3].strip() if opening_indent < 4 else ''
        else:
            yield None, raw


def _section_parts(text):
    headings = []
    for language, raw in _markdown_parts(text):
        heading = language is None and re.match(r'^\s*(#{1,6})\s+(.+?)\s*#*\s*$', raw)
        if heading:
            level = len(heading[1])
            headings = [(n, h) for n, h in headings if n < level]
            headings.append((level, _plain(heading[2]).lower()))
            if not re.match(r'^A\d+\b', _plain(heading[2])):
                continue
            raw = heading[2]
        yield language, raw, [h for _, h in headings]


def _sections(text, *, include_logs=False):
    """Yield prose lines with their current heading ancestry, excluding fences."""
    for language, raw, headings in _section_parts(text):
        if language is None:
            yield raw, headings
        elif include_logs and language in ('text', 'log', 'console'):
            for line in raw.splitlines():
                yield line, headings


def _history(headings):
    return any(re.match(r'^(?:\d{4}-\d\d-\d\d\s+)?(?:历史|归档|history\b|historical\b|archived\b)', h)
               for h in headings)


def _evidence(headings):
    return any(re.match(r'^(?:evidence\b|验收证据|证据)', h) for h in headings)


def result_blocks(text, *, ticket=False):
    for language, raw, headings in _section_parts(text):
        if language == 'acceptance-results' and not _history(headings) and (not ticket or _evidence(headings)):
            yield raw


def current_evidence(text):
    """Keep current notes and explicit log blocks, excluding archived subsections."""
    for line, headings in _sections(text, include_logs=True):
        if _evidence(headings) and not _history(headings) and line.strip():
            yield _plain(line).strip()


def _acceptance_heading(headings):
    return any(re.search(r'acceptance|testing decisions|验收|测试决策', h, re.I) for h in headings)


_ROW_PREFIX = r'^\s*(?:(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?|\|\s*)'


def criterion(row):
    row = _plain(row)
    table = re.match(r'^\s*\|\s*(A\d+)\s*\|\s*(R\d+(?:\s*[,，、/]\s*R\d+)*)\s*\|([^|]*)', row)
    if table:
        return [table[1]], set(re.findall(r'R\d+', table[2])), table[3].strip()
    row = re.sub(_ROW_PREFIX, '', row)
    match = re.match(r'\s*(A\d+(?:\s*[/,，、]\s*A\d+)*)\s*[(（]([^）)]+)[)）](.*)$', row)
    if not match:
        return None
    return (re.findall(r'\bA\d+\b', match.group(1)),
            set(re.findall(r'\bR\d+\b', match.group(2))), match.group(3).strip(' :：|'))


def has_outcome(outcome):
    """Whether a criterion has an observable assertion rather than a placeholder."""
    return bool(outcome and not re.fullmatch(
        r'(?i)(?:pending|tbd|todo|待定|待补充|待填写|<[^>]+>|[\s()（）R\d]+)', outcome.strip()))


def specification(text):
    """Return exact acceptance definitions and their rule references.

    Definitions live in Acceptance/Testing Decisions sections. The historical
    headingless ``- A1 (R1): outcome`` format remains supported.
    """
    lines = list(_sections(text))
    scoped = any(_acceptance_heading(h) for _, h in lines)
    definitions = {}
    for line, headings in lines:
        if scoped and not _acceptance_heading(headings):
            continue
        parts = criterion(line)
        if parts is None:
            if scoped and re.match(r'^\s*A\d+\b', re.sub(_ROW_PREFIX, '', _plain(line))):
                raise ValueError(line.strip() + ': malformed Spec acceptance definition')
            continue
        ids, refs, outcome = parts
        for ident in ids:
            if ident in definitions:
                raise ValueError(ident + ': duplicate Spec definition')
            if not refs or not has_outcome(outcome):
                raise ValueError(ident + ': Spec definition requires rules and an outcome')
            definitions[ident] = refs.copy()
    return definitions


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(str(key) + ': duplicate JSON key')
        result[key] = value
    return result


def load_results(record_path, spec_path):
    """Read and hash Spec/results once; leave unrelated pending results valid."""
    spec_path = local_path(Path.cwd(), spec_path)
    spec_bytes = _read(spec_path)
    definitions = specification(spec_bytes.decode('utf-8-sig'))
    if not definitions:
        raise ValueError('Spec has no acceptance definitions')
    paths = record_path if isinstance(record_path, (list, tuple)) else [record_path]
    if not paths:
        raise ValueError('Expected at least one results file')
    results, owners, sources = {}, {}, []
    seen = set()
    for value in paths:
        path = local_path(Path.cwd(), value)
        if path in seen:
            raise ValueError('Duplicate results file: ' + str(path))
        seen.add(path)
        record_bytes = _read(path)
        data = _results_document(record_bytes)
        if local_path(path.parent, data.get('spec')) != spec_path:
            raise ValueError('Results refer to a different Spec: ' + str(path))
        for ident, result in data['results'].items():
            if ident not in definitions:
                raise ValueError(ident + ': unknown acceptance ID')
            if ident in results:
                raise ValueError(ident + ': duplicate result across files')
            if not isinstance(result, dict) or not isinstance(result.get('status'), str):
                raise ValueError(ident + ': result requires a status')
            results[ident] = result
            owners[ident] = path
        sources.append({'path': str(path), 'sha256': hashlib.sha256(record_bytes).hexdigest()})
    return {'definitions': definitions, 'spec_sha256': hashlib.sha256(spec_bytes).hexdigest(),
            'source_records': sources, 'result_paths': owners, 'results': results}


def _results_document(record_bytes):
    text = record_bytes.decode('utf-8-sig')
    if text.lstrip().startswith('{'):
        payload = text
    else:
        blocks = list(result_blocks(text))
        if len(blocks) != 1:
            raise ValueError('Expected exactly one acceptance-results JSON block')
        payload = blocks[0]
    data = json.loads(payload, object_pairs_hook=_unique_object)
    if not isinstance(data, dict) or not isinstance(data.get('results'), dict):
        raise ValueError('Expected an object containing spec and results')
    return data


def select_results(state, ids):
    """Require selected IDs to have passed, readable local evidence; hash it."""
    selected = []
    for ident in sorted(set(ids)):
        try:
            if ident not in state['definitions']:
                raise ValueError('unknown acceptance ID')
            result = state['results'].get(ident)
            if result is None:
                raise ValueError('missing result')
            if result['status'] != 'passed':
                raise ValueError('result is ' + result['status'])
            path = local_path(state['result_paths'][ident].parent, result.get('evidence'))
            evidence = _read(path)
            if not evidence.strip():
                raise ValueError('empty evidence: ' + str(path))
            selected.append({'id': ident, 'path': str(path), 'sha256': hashlib.sha256(evidence).hexdigest()})
        except (ValueError, OSError) as error:
            raise AcceptanceError([ident], str(error)) from error
    return selected


def ticket_values(text, field):
    """Read metadata from prose, preserving relative Markdown links."""
    pattern = re.compile(r'^\s*(?:[-*+]\s+)?' + re.escape(field) + r':\s*(.*?)\s*$', re.I)
    fields = []
    for line, headings in _sections(text):
        if _history(headings) or any(re.search(r'evidence|证据', heading, re.I) for heading in headings):
            continue
        if field.lower() == 'spec':
            line = re.sub(r'^\s*((?:[-*+]\s+)?)\x60?Spec:\x60?', r'\1Spec:', line.replace('**', ''), flags=re.I)
        else:
            line = _plain(line)
        if match := pattern.match(line):
            fields.append(match[1].strip(' \x60'))
    return fields


def check_ticket_spec(text, spec_path, ticket_path):
    """Bind Markdown links to the ticket directory; allow historical bare repository paths."""
    spec_path = local_path(Path.cwd(), spec_path)
    fields = ticket_values(text, 'Spec')
    if len(fields) != 1 or not fields[0]:
        raise ValueError('Ticket requires one explicit local Spec: field; supplement the export or use the local original')
    value = fields[0]
    link = re.fullmatch(r'\[[^\]]+\]\(([^)]+)\)', value)
    target = link.group(1).split('#')[0] if link else value
    parent = local_path(Path.cwd(), ticket_path).parent
    try:
        bound = local_path(parent, target)
    except ValueError as error:
        raise ValueError('Ticket requires a local Spec binding; supplement the export or use the local original: ' + str(error)) from error
    if not link and not bound.exists():
        root = next((base for base in (parent, *parent.parents)
                     if (base / '.git').exists() or (base / 'AGENTS.md').is_file()), None)
        if root is not None:
            bound = local_path(root, target)
    if bound != spec_path:
        raise ValueError('Ticket refers to a different Spec: ' + str(bound))


def ticket_ids(text, spec_path, ticket_path, definitions=None):
    check_ticket_spec(text, spec_path, ticket_path)
    if definitions is None:
        definitions = specification(_read(local_path(Path.cwd(), spec_path)).decode('utf-8-sig'))
    ids = set()
    for assigned, refs, _ in ticket_rows(text):
        expected = set()
        for ident in assigned:
            if ident not in definitions:
                raise ValueError(ident + ': unknown acceptance ID')
            expected.update(definitions[ident])
            ids.add(ident)
        if refs != expected:
            raise ValueError('/'.join(assigned) + ': incorrect Spec rule references')
    if not ids:
        raise ValueError('Ticket has no assigned acceptance rows')
    fields = ticket_values(text, 'Rules')
    if fields:
        if len(fields) != 1:
            raise ValueError('Ticket requires a single Rules field')
        declared = set(re.findall(r'\bR\d+\b', fields[0]))
        covered = set.union(*(definitions[ident] for ident in ids))
        if declared != covered:
            raise ValueError('Ticket Rules differ from assigned criteria: ' + ', '.join(sorted(declared ^ covered)))
    return ids


def ticket_rows(text):
    """Yield (ID list, rule set, outcome) from assigned acceptance checkboxes."""
    lines = list(_sections(text))
    scoped = any(_acceptance_heading(headings) for _, headings in lines)
    for line, headings in lines:
        if scoped and not _acceptance_heading(headings):
            continue
        if _history(headings) or any(re.search(r'evidence|证据', heading, re.I) for heading in headings):
            continue
        if not re.match(r'^\s*[-*+]\s+\[[ xX]\]\s+', line):
            continue
        parts = criterion(line)
        if parts is None:
            if scoped:
                raise ValueError('Acceptance row requires an A ID and rule references')
            continue
        yield parts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spec', required=True, type=Path)
    parser.add_argument('--results', required=True, type=Path, action='append')
    parser.add_argument('--ticket', type=Path)
    args = parser.parse_args(argv)
    try:
        state = load_results(args.results, args.spec)
        ids = state['definitions']
        if args.ticket:
            path = local_path(Path.cwd(), args.ticket)
            ids = ticket_ids(_read(path).decode('utf-8-sig'), args.spec, path, state['definitions'])
        print(json.dumps({'spec_sha256': state['spec_sha256'], 'source_records': state['source_records'],
                          'acceptance': select_results(state, ids)}, ensure_ascii=False))
        return 0
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
