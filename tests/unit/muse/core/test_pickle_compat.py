"""Tests for src/muse/core/pickle_compat.py: files written under the old module paths."""

import io
import pickle
from pathlib import Path

import pytest

import muse.core.muse_memory as mm
from muse.core.dj_persona import DJPersona
from muse.core.pickle_compat import _MOVED_MODULES, load_pickle
from muse.library_data.media_track import MediaTrack
from muse.utils.globals import PlaylistSortType

_ROOT = Path(__file__).resolve().parents[4]


def _pickled_under_old_paths(obj) -> bytes:
    # Protocol 2 writes a class as "c<module>\n<name>\n", with no length to adjust.
    data = pickle.dumps(obj, protocol=2)
    assert b"cmuse.core." in data
    return data.replace(b"cmuse.utils.", b"cutils.").replace(b"cmuse.core.", b"cmuse.")


@pytest.mark.unit
@pytest.mark.parametrize("module", sorted(_MOVED_MODULES.values()))
def test_target_module_exists(module):
    path = _ROOT / ("src" if module.startswith("muse.") else "") / module.replace(".", "/")
    assert path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


@pytest.mark.unit
@pytest.mark.parametrize("stored, expected", [
    (b"cmuse.dj_persona\nDJPersona\n.", DJPersona),
    (b"cutils.globals\nPlaylistSortType\n.", PlaylistSortType),
    (b"clibrary_data.media_track\nMediaTrack\n.", MediaTrack),
])
def test_class_is_found_under_its_old_path(stored, expected):
    assert load_pickle(io.BytesIO(stored)) is expected


@pytest.mark.unit
def test_class_is_found_under_its_current_path():
    assert load_pickle(io.BytesIO(pickle.dumps(DJPersona))) is DJPersona


@pytest.mark.unit
def test_memory_file_with_old_paths_is_loaded(tmp_path, monkeypatch):
    path = tmp_path / "muse_memory"
    monkeypatch.setattr(mm, "resolve_cache_file", lambda name: str(path))
    memory = mm.MuseMemory()
    memory.tracks_since_last_topic = 7
    memory._historical_snapshots[1.0] = mm.SpotProfileSnapshot(
        1.0, "Before", "After", True, None, None, None, None, None,
    )
    path.write_bytes(_pickled_under_old_paths(memory))

    loaded = mm.MuseMemory()

    assert loaded.tracks_since_last_topic == 7
    assert loaded._historical_snapshots == memory._historical_snapshots
    assert loaded.persona_manager.personas.keys() == memory.persona_manager.personas.keys()
