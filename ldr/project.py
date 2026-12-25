"""Where a run's project is, found without importing the rest of LDR.

The launcher needs this to choose the project's interpreter before anything else loads.
"""

from __future__ import annotations

import importlib.util
import os
import tempfile

KNOWN_RUNNERS = {"unittest", "pytest", "doctest", "pdb", "cProfile", "trace", "timeit"}
PROJECT_MARKERS = (".git", "pyproject.toml", "setup.cfg", "setup.py", "tox.ini")


def target_origin(mode: str, target: str, rest: list[str]) -> str | None:
    if mode in ("run", "pytest"):
        file_part = target.split("::", 1)[0]
        return os.path.realpath(file_part) if os.path.exists(file_part) else None
    module_target = target
    if target in KNOWN_RUNNERS:
        module_target = next((item for item in rest if item and not item.startswith("-")), "")
    if not module_target:
        return None
    candidate = module_target.split("::", 1)[0]
    while candidate:
        try:
            spec = importlib.util.find_spec(candidate)
        except (AttributeError, ImportError, ModuleNotFoundError, ValueError):
            spec = None
        if spec and spec.origin:
            return os.path.realpath(spec.origin)
        candidate = candidate.rsplit(".", 1)[0] if "." in candidate else ""
    return None


def infer_project_root(mode: str, target: str, rest: list[str], cwd: str) -> str:
    origin = target_origin(mode, target, rest)
    start = os.path.dirname(origin) if origin and os.path.isfile(origin) else (origin or cwd)
    fallback = current = os.path.realpath(start)
    generic_roots = {
        os.path.realpath(os.path.abspath(os.sep)),
        os.path.realpath(tempfile.gettempdir()),
    }
    while True:
        if current not in generic_roots and any(
            os.path.exists(os.path.join(current, marker)) for marker in PROJECT_MARKERS
        ):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return fallback
        if (
            mode == "pytest"
            and parent == cwd
            and cwd not in generic_roots
            and os.path.basename(current).lower() in {"test", "tests"}
        ):
            # A markerless project may keep its source beside the test directory.
            fallback = cwd
        current = parent


def detect_runner(target: str, arguments: list[str]) -> str:
    """Resolve run's target without executing package initializers.

    Directories, node ids and pytest-named files are pytest targets. Other
    existing Python files are scripts, including helpers inside tests/.
    """
    from importlib.machinery import PathFinder

    path = target.split('::', 1)[0]
    if not os.path.exists(path):
        if '::' in target or '/' in target or '\\' in target or target.endswith('.py'):
            raise ValueError(f'target does not exist: {path}')
        parts = target.split('.')
        if not all(part.isidentifier() for part in parts):
            raise ValueError(f'target not found: {target}')
        search = None
        for index in range(len(parts)):
            name = '.'.join(parts[:index + 1])
            spec = PathFinder.find_spec(name, search)
            if spec is None:
                raise ValueError(f'module not found: {target}')
            search = spec.submodule_search_locations
            if index + 1 < len(parts) and search is None:
                raise ValueError(f'module not found: {target}')
        return 'module'
    if '::' in target:
        return 'pytest'
    if os.path.isdir(path):
        if os.path.isfile(os.path.join(path, '__main__.py')):
            raise ValueError(f'ambiguous directory with a script entry point: {target}; use its dotted module name or an explicit test file')
        return 'pytest'
    import ast
    try:
        with open(path, encoding="utf-8-sig") as source:
            syntax = ast.parse(source.read(), filename=path)
    except (OSError, UnicodeError, SyntaxError):
        syntax = None
    if syntax is not None:
        tests = any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
            or isinstance(node, ast.ClassDef) and (
                node.name.startswith("Test") and any(isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name.startswith("test_") for member in node.body) or any(
                    isinstance(base, ast.Attribute) and base.attr == "TestCase"
                    or isinstance(base, ast.Name) and base.id == "TestCase" for base in node.bases))
            for node in syntax.body)
        script_entry = any(isinstance(node, ast.If) and "__name__" in ast.unparse(node.test)
                           and "__main__" in ast.unparse(node.test) for node in syntax.body)
        if tests and script_entry:
            raise ValueError(f"ambiguous script entry point and test definitions: {target}")
        if tests:
            return "pytest"
    basename = os.path.basename(path)
    if basename.startswith('test_') or basename.endswith('_test.py'):
        return 'pytest'
    # Several explicit test targets cannot silently turn a script into pytest.
    for item in arguments:
        if item.startswith('-'):
            break
        candidate = item.split('::', 1)[0]
        name = os.path.basename(candidate)
        if os.path.exists(candidate) and (
            os.path.isdir(candidate) or '::' in item
            or name.startswith('test_') or name.endswith('_test.py')
        ):
            raise ValueError(f'ambiguous script and pytest targets: {target}, {item}')
    return 'run'
