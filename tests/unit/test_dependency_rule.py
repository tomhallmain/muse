"""Guards which of the repo's top-level packages may import which.

``lib`` imports only ``lib``, ``extensions`` only ``extensions`` and ``lib``, and
``muse`` nothing from the launcher, ``scripts`` or ``tests``. Reads the imports from the
source, so those inside functions count as well.
"""

import ast
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_OURS = {"build_exe", "extensions", "lib", "main", "muse", "run_tts", "scripts", "src", "tests"}
_ALLOWED = {
    "lib": {"lib"},
    "extensions": {"extensions", "lib"},
    "muse": {"muse", "extensions", "lib"},
    "main": {"muse"},
}


def _sources(top):
    single = _ROOT / f"{top}.py"
    folder = _ROOT / "src" / top if top == "muse" else _ROOT / top
    return [single] if single.is_file() else sorted(folder.rglob("*.py"))


def _imported_modules(path):
    # utf-8-sig: a byte order mark is legal in a source file and ast rejects it.
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            yield node.module


def _violations(top):
    found = set()
    for path in _sources(top):
        for module in _imported_modules(path):
            package = module.split(".")[0]
            if package in _OURS and package not in _ALLOWED[top]:
                found.add((path.relative_to(_ROOT).as_posix(), module))
    return found


@pytest.mark.parametrize("top", sorted(_ALLOWED))
def test_package_was_found(top):
    assert _sources(top)


@pytest.mark.parametrize("top", sorted(_ALLOWED))
def test_imports_only_what_the_rule_allows(top):
    assert sorted(_violations(top)) == []


def test_src_holds_only_the_package():
    """src is on the import path, so anything else in it would be importable too."""
    assert [p.name for p in (_ROOT / "src").iterdir() if p.name != "__pycache__"] == ["muse"]


@pytest.mark.parametrize("top", ["scripts", "tests"])
def test_nothing_is_imported_through_src(top):
    """``import src.x`` would load a second copy of a module, singletons included."""
    offenders = [
        path.relative_to(_ROOT).as_posix()
        for path in _sources(top)
        if any(module.split(".")[0] == "src" for module in _imported_modules(path))
    ]
    assert offenders == []
