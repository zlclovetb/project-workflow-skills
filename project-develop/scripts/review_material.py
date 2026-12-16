"""Suggest review inputs locally. Never send code or infer that coverage is complete."""
import argparse
import ast
import json
from pathlib import Path
import re
import subprocess

from review_gate import git, git_changes


def suggest(root, logs=()):
    changes = git_changes(root, 'HEAD')
    new = set(p.decode() for p in git(root, 'ls-files', '--others', '--exclude-standard', '-z').split(b'\0') if p)
    functions, inspect, methods = {}, [], {}
    for path in sorted(new | changes.keys()):
        file = root / path
        names = set()
        if path.endswith('.py') and not file.is_symlink() and file.is_file() and file.resolve().is_relative_to(root):
            try:
                tree = ast.parse(file.read_bytes())
                if path in new:
                    ranges = [(1, float('inf'))]
                else:
                    diff = git(root, 'diff', '--no-ext-diff', '--no-textconv', '-U0', 'HEAD', '--', path)
                    ranges = [(int(start), int(start) + int(count or 1) - 1) for start, count in
                              re.findall(rb'(?m)^@@ -[\d,]+ \+(\d+)(?:,(\d+))? @@', diff)]
                for start, end in ranges:
                    matches = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                               and n.lineno <= end and n.end_lineno >= start}
                    if not matches or start > end:
                        inspect.append(path)
                    names.update(matches)
            except (SyntaxError, ValueError):
                pass
        if names:
            functions[path] = sorted(names)
            methods[Path(path).stem] = {n.name for cls in ast.walk(tree) if isinstance(cls, ast.ClassDef)
                                        for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                                        and n.name in names}
        else:
            inspect.append(path)
    callers, tests = [], []
    modules = {Path(path).stem: set(names) for path, names in functions.items()}
    if modules:
        # shortcut: suggest static Python calls. Check dynamic dispatch and re-exports separately.
        scan = subprocess.run(['git', '-C', str(root), 'grep', '-l', '-z', '-I', '-w', '-E',
                               '|'.join(map(re.escape, sorted(modules))), '--', '*.py'],
                              capture_output=True, timeout=30)
        if scan.returncode not in (0, 1):
            scan.check_returncode()
        for path in sorted(set(scan.stdout.decode().split('\0')) | functions.keys()):
            file = root / path
            if not path or not file.is_file() or file.is_symlink() or not file.resolve().is_relative_to(root):
                continue
            try:
                tree = ast.parse(file.read_bytes())
            except (SyntaxError, ValueError):
                inspect.append(path)
                continue
            current = file.stem
            names = set(functions.get(path, ()))
            attrs = set(methods.get(current, ()))
            imports = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        module = alias.name.split('.')[-1]
                        if module in modules:
                            imports[alias.asname or alias.name] = modules[module]
                            attrs.update(methods[module])
                elif isinstance(node, ast.ImportFrom):
                    module = (node.module or '').split('.')[-1]
                    if module in modules:
                        attrs.update(methods[module])
                        names.update(a.asname or a.name for a in node.names if a.name in modules[module])
            target = tests if re.search(r'(^|/)(tests?/|test_)|_test\.py$', path) else callers
            for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
                f = call.func
                matches = isinstance(f, ast.Name) and f.id in names
                if isinstance(f, ast.Attribute):
                    owner = getattr(f.value, 'id', '')
                    matches = f.attr in attrs or f.attr in imports.get(owner, ())
                if matches:
                    target.append(f'{path}:{call.lineno}-{call.end_lineno}')
    evidence = []
    for log in logs:
        file = (root / log).resolve()
        name = file.relative_to(root).as_posix()
        with file.open(encoding='utf-8', errors='replace') as stream:
            for line, text in enumerate(stream, 1):
                if re.match(r'^(Ran \d+ tests? in |OK\b|FAILED\b|FAIL:|ERROR:|[= ]*\d+ (?:passed|failed)|[#ℹ] (?:pass|fail|tests) )', text):
                    evidence.append(f'{name}:{line}-{line}')
    return dict(diff=sorted(changes), file=sorted(new), functions=functions, callers=callers, tests=tests,
                evidence=evidence, inspect=sorted(set(inspect)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log', action='append', default=[])
    print(json.dumps(suggest(Path.cwd().resolve(), parser.parse_args().log), ensure_ascii=False))
