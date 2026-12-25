"""
src/muse/core and src/muse/integrations are independent of the UI framework: no module in them may import
muse.app, muse.ui or PySide6 at runtime. Imports under `if TYPE_CHECKING:` are allowed,
since they exist only for type hints.

Checked by parsing the source, so the modules are not imported.
"""

import ast
from pathlib import Path

import pytest

MUSE_DIR = Path(__file__).resolve().parents[3] / "src" / "muse"
CHECKED_DIRS = [MUSE_DIR / "core", MUSE_DIR / "integrations"]
FORBIDDEN = ("muse.app", "muse.ui", "PySide6")


def _is_type_checking_block(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or \
        (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def _runtime_imports(tree: ast.AST):
    """Imported module names, skipping `if TYPE_CHECKING:` bodies."""
    stack = [tree]
    while stack:
        node = stack.pop()
        if _is_type_checking_block(node):
            stack.extend(node.orelse)
            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.lineno, node.module
        stack.extend(ast.iter_child_nodes(node))


def _violations():
    found = []
    for path in sorted(p for folder in CHECKED_DIRS for p in folder.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, module in _runtime_imports(tree):
            if any(f"{module}.".startswith(f"{name}.") for name in FORBIDDEN):
                found.append(f"{path.relative_to(MUSE_DIR.parent).as_posix()}:{lineno} imports {module}")
    return found


@pytest.mark.unit
def test_muse_sources_found():
    assert all(any(folder.glob("*.py")) for folder in CHECKED_DIRS)


@pytest.mark.unit
def test_muse_does_not_import_ui_at_runtime():
    assert _violations() == []
