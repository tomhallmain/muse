"""Guards which of the repo's top-level packages may import which.

``lib`` imports only ``lib``, ``extensions`` only ``extensions`` and ``lib``, and
the application nothing from ``scripts`` or ``tests``. Reads the imports from the
source, so those inside functions count as well.
"""

import ast
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_APPLICATION = {"app_qt", "library_data", "muse", "tts", "ui_qt", "utils"}
_OURS = _APPLICATION | {"build_exe", "extensions", "lib", "run_tts", "scripts", "src", "tests"}
_ALLOWED = {
    "lib": {"lib"},
    "extensions": {"extensions", "lib"},
    **{name: _APPLICATION | {"extensions", "lib"} for name in _APPLICATION},
}

# Imports that break the rule and are still to be resolved. Only ever shrinks.
_OPEN_EXCEPTIONS = {
    ("extensions/bluesky_api.py", "utils.config"),
    ("extensions/extension_filer.py", "library_data.media_track"),
    ("extensions/extension_filer.py", "utils.config"),
    ("extensions/extension_filer.py", "utils.globals"),
    ("extensions/extension_manager.py", "library_data.blacklist"),
    ("extensions/extension_manager.py", "library_data.composer"),
    ("extensions/extension_manager.py", "library_data.media_track"),
    ("extensions/extension_manager.py", "muse.playback_config_master"),
    ("extensions/extension_manager.py", "muse.prompter"),
    ("extensions/extension_manager.py", "muse.track_affinity"),
    ("extensions/extension_manager.py", "utils.app_info_cache"),
    ("extensions/extension_manager.py", "utils.config"),
    ("extensions/extension_manager.py", "utils.globals"),
    ("extensions/extension_manager.py", "utils.name_ops"),
    ("extensions/hacker_news_souper.py", "library_data.blacklist"),
    ("extensions/lastfm_api.py", "utils.config"),
    ("extensions/lastfm_api.py", "utils.db"),
    ("extensions/library_extender.py", "utils.app_info_cache"),
    ("extensions/library_extender.py", "utils.config"),
    ("extensions/library_extender_q_dict.py", "utils.globals"),
    ("extensions/llm_adapter.py", "utils.llm_config"),
    ("extensions/mastodon_api.py", "utils.config"),
    ("extensions/musicbrainz_api.py", "utils.db"),
    ("extensions/news_api.py", "library_data.blacklist"),
    ("extensions/news_api.py", "utils.config"),
    ("extensions/open_weather.py", "utils.config"),
    ("extensions/reddit_api.py", "utils.config"),
    ("extensions/social_filter.py", "library_data.blacklist"),
    ("extensions/social_filter.py", "utils.globals"),
    ("lib/multi_display_qt.py", "utils.app_info_cache"),
    ("lib/sleep_prevention.py", "utils.globals"),
    ("lib/vlc_plugin_cache.py", "utils.config"),
}


def _sources(top):
    single = _ROOT / f"{top}.py"
    return [single] if single.is_file() else sorted((_ROOT / top).rglob("*.py"))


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


def _open_exceptions(top):
    return {entry for entry in _OPEN_EXCEPTIONS if entry[0].split("/")[0].removesuffix(".py") == top}


@pytest.mark.parametrize("top", sorted(_ALLOWED))
def test_package_was_found(top):
    assert _sources(top)


@pytest.mark.parametrize("top", sorted(_ALLOWED))
def test_no_new_violation(top):
    assert sorted(_violations(top) - _open_exceptions(top)) == []


@pytest.mark.parametrize("top", sorted(_ALLOWED))
def test_resolved_exceptions_are_removed_from_the_list(top):
    assert sorted(_open_exceptions(top) - _violations(top)) == []


@pytest.mark.parametrize("top", ["scripts", "tests"])
def test_nothing_is_imported_through_src(top):
    """``import src.x`` would load a second copy of a module, singletons included."""
    offenders = [
        path.relative_to(_ROOT).as_posix()
        for path in _sources(top)
        if any(module.split(".")[0] == "src" for module in _imported_modules(path))
    ]
    assert offenders == []
