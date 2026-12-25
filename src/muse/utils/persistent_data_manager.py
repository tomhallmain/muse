"""
Persistent data manager for the PySide6 (Qt) UI context.

Load/store populates muse.ui window class-level data (e.g. SearchWindow.recent_searches)
so that the Qt app sees recent searches, favorites, etc.
"""

from muse.integrations.extension_manager import ExtensionManager
from muse.library_data.library_data import LibraryData
from muse.core.muse_memory import muse_memory
from muse.core.playback_state import PlaybackStateManager
from muse.core.playlist import Playlist
from muse.core.schedules_manager import SchedulesManager
from muse.ui.composers_window import ComposersWindow
from muse.ui.favorites_window import FavoritesWindow
from muse.ui.forms_window import FormsWindow
from muse.ui.search_window import SearchWindow
from muse.utils.audio_device_manager import AudioDeviceManager


class PersistentDataManager:
    """Load/store persistent data into UI window classes."""

    _is_loaded = False

    @staticmethod
    def store():
        muse_memory.save()
        LibraryData.store_caches()
        Playlist.store_recently_played_lists()
        SchedulesManager.store_schedules()
        ExtensionManager.store_extensions()
        SearchWindow.store_recent_searches()
        ComposersWindow.store_recent_searches()
        FormsWindow.store_recent_searches()
        FavoritesWindow.store_favorites()
        AudioDeviceManager.store_settings()
        PlaybackStateManager.store_override_sort_config()

    @staticmethod
    def load():
        if PersistentDataManager._is_loaded:
            return

        muse_memory.load()
        LibraryData.load_directory_cache()
        LibraryData.load_media_track_cache()
        Playlist.load_recently_played_lists()
        SchedulesManager.set_schedules()
        ExtensionManager.load_extensions()
        SearchWindow.load_recent_searches()
        ComposersWindow.load_recent_searches()
        FormsWindow.load_recent_searches()
        FavoritesWindow.load_favorites()
        AudioDeviceManager.load_settings()
        PlaybackStateManager.load_override_sort_config()

        PersistentDataManager._is_loaded = True
