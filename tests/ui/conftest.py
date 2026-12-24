"""
Qt / PySide6 test harness.

Env bootstrap lives in ``tests/conftest.py`` (not duplicated here), which also
applies the ``ui`` marker to everything in this tree.
See ``tests/docs/DATA_CACHE_ISOLATION.md`` for metadata JSON and cache isolation.
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from tests.utils.metadata_isolation import (
    apply_metadata_paths_to_config,
    copy_example_metadata_to,
    reload_metadata_singletons,
)
from tests.utils.ui_window_helpers import (
    make_mock_app_actions,
    make_qt_master,
    seed_library_data_from_tracks,
)

@pytest.fixture(scope="session")
def qapp():
    """Single ``QApplication`` for the UI test session."""
    instance = QApplication.instance()
    if instance is None:
        instance = QApplication([])
    yield instance


@pytest.fixture
def qt_master(qapp):
    master = make_qt_master(qapp)
    yield master
    master.close()
    qapp.processEvents()


@pytest.fixture
def mock_app_actions():
    return make_mock_app_actions()


@pytest.fixture(autouse=True)
def bypass_multi_display_positioning(monkeypatch):
    """Avoid ``QWidget.screen()`` during SmartWindow construction (Windows/offscreen)."""
    from tests.utils.qt_display_test_bypass import install_display_position_bypass

    install_display_position_bypass(monkeypatch)


@pytest.fixture(autouse=True)
def isolated_metadata_files(tmp_path, monkeypatch):
    """Writable copies of example metadata JSON; reload data singletons."""
    import importlib

    import utils
    from utils.config import Config

    config_module = importlib.import_module("utils.config")
    config_instance = (
        utils.config
        if isinstance(utils.config, Config)
        else config_module.config
    )

    paths = copy_example_metadata_to(tmp_path / "metadata")
    apply_metadata_paths_to_config(config_instance, paths)
    reload_metadata_singletons(monkeypatch)
    yield paths


@pytest.fixture
def fixture_library_data(audio_library_media_tracks, audio_library_dir):
    return seed_library_data_from_tracks(
        audio_library_media_tracks,
        audio_library_dir,
    )


def _reset_window_state():
    """Reset all known window class-level singletons and recent-item lists."""
    from ui_qt.blacklist_preview_window import BlacklistPreviewWindow
    from ui_qt.composers_window import ComposersWindow
    from ui_qt.configuration_window import ConfigurationWindow
    from ui_qt.favorites_window import FavoritesWindow
    from ui_qt.artists_window import ArtistsWindow
    from ui_qt.forms_window import FormsWindow
    from ui_qt.genres_window import GenresWindow
    from ui_qt.history_window import HistoryWindow
    from ui_qt.instruments_window import InstrumentsWindow
    from ui_qt.library_window import LibraryWindow
    from ui_qt.playlist_window import MasterPlaylistWindow
    from ui_qt.search_window import SearchWindow
    from ui_qt.weather_window import WeatherWindow

    SearchWindow.recent_searches = []
    SearchWindow.top_level = None
    FavoritesWindow.recent_favorites = []
    FavoritesWindow.top_level = None
    ComposersWindow.recent_searches = []
    ComposersWindow.top_level = None
    ComposersWindow.details_window = None
    FormsWindow.recent_searches = []
    FormsWindow.top_level = None
    FormsWindow.details_window = None
    GenresWindow.recent_searches = []
    GenresWindow.top_level = None
    GenresWindow.details_window = None
    ArtistsWindow.recent_searches = []
    ArtistsWindow.top_level = None
    ArtistsWindow.details_window = None
    InstrumentsWindow.recent_searches = []
    InstrumentsWindow.top_level = None
    InstrumentsWindow.details_window = None
    ConfigurationWindow.top_level = None
    HistoryWindow.top_level = None
    LibraryWindow.top_level = None
    MasterPlaylistWindow.top_level = None
    BlacklistPreviewWindow.top_level = None
    WeatherWindow.top_level = None
    WeatherWindow.CITY = None


@pytest.fixture(autouse=True)
def reset_ui_window_state():
    """Clear class-level UI lists so tests do not share recent searches/favorites."""
    from muse.core.playback_config_master import PlaybackConfigMaster
    from muse.core.playback_state import PlaybackStateManager

    _reset_window_state()
    PlaybackStateManager.reset()
    PlaybackConfigMaster.open_configs.clear()

    yield

    PlaybackStateManager.reset()
    PlaybackConfigMaster.open_configs.clear()
    _reset_window_state()
