"""Project path setup and library data initialisation for manual test scripts.

These helpers load **production** caches from the project root (or from
``MUSE_CACHE_DIR`` / ``MUSE_CONFIGS_DIR`` if set). They are not used by pytest.

Usage from a script under ``tests/scripts/``::

    from tests.utils.project_setup import ensure_project_root, load_library_data

    ensure_project_root()
    library_data = load_library_data()
"""

import os
import sys


_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def ensure_project_root():
    """Insert the project root and ``src`` into ``sys.path`` if they are not already there."""
    for path in (_PROJECT_ROOT, os.path.join(_PROJECT_ROOT, "src")):
        if path not in sys.path:
            sys.path.insert(0, path)


def get_project_root() -> str:
    return _PROJECT_ROOT


def load_library_data():
    """Load directory / media-track / recently-played caches and return a
    fresh ``LibraryData`` instance.  Prints progress to stdout."""
    ensure_project_root()
    from muse.library_data.library_data import LibraryData
    from muse.core.playlist import Playlist

    print("Loading caches...")
    LibraryData.load_directory_cache()
    LibraryData.load_media_track_cache()
    Playlist.load_recently_played_lists()
    return LibraryData()


def load_fixture_library_callbacks():
    """Return data callbacks backed by ``tests/fixtures/audio_library`` (120 tracks).

    Use for manual scripts when you want playlist/sort checks without production caches.
    Requires ``ffmpeg`` on first run if the library has not been generated yet.
    """
    ensure_project_root()
    from tests.fixtures.audio_fixtures import build_fixture_callbacks, ensure_audio_library

    print("Ensuring generated audio fixture library...")
    ensure_audio_library()
    return build_fixture_callbacks()
