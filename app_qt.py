"""
Muse application UI using PySide6 (Qt for Python).
Full UI is ported to muse.ui; this is the main window and entry point.
"""
from copy import deepcopy
import logging
import os
import signal
import sys
import time
import threading
import traceback
from typing import Optional

from lib.vlc_plugin_cache import ensure_vlc_plugin_cache_if_stale
from muse.utils.config import config

ensure_vlc_plugin_cache_if_stale(config.auto_fix_vlc_plugin_cache)

from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QLabel,
    QPushButton,
    QSlider,
    QComboBox,
    QCheckBox,
    QProgressBar,
    QMenu,
    QFrame,
    QMessageBox,
    QSizePolicy,
)
from PySide6.QtCore import Qt, QTimer, Signal, QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QIcon, QShortcut, QKeySequence, QKeyEvent

from muse.ui.custom_title_bar import FramelessWindowMixin, WindowResizeHandler
from lib.multi_display_qt import SmartMainWindow

from muse.utils.globals import Globals, PlaylistSortType, PlaybackMasterStrategy, ProtectedActions
from muse.core.playback_state import PlaybackStateManager
from muse.library_data.library_data import LibraryData
from muse.ui.app_actions import AppActions
from muse.ui.auth.password_utils import require_password
from muse.ui.app_style import AppStyle
from muse.ui.media_frame import MediaFrame
from muse.core.run import Run
from muse.core.run_config import RunConfig
from muse.utils.persistent_data_manager import PersistentDataManager
from lib.debounce_qt import QtDebouncer
from lib.qt_alert import qt_alert
from lib.media_keys import MediaKeyHandler
from muse.utils.app_info_cache import app_info_cache
from lib.app_paths import resource_path
from muse.utils.crash_log import enable_fault_log
from muse.utils.unpack_cleanup import remove_stale_unpack_dirs
from muse.utils.version import describe as describe_version, source_drift
from muse.utils.spinning_record import SpinningRecordVideos
from muse.utils.runner_app_config import RunnerAppConfig
from lib.ffmpeg_handler import FFmpegHandler
from lib.job_queue import JobQueue
from lib.logging_setup import get_logger, set_logger_level
from lib.temp_dir import TempDir
from lib.translations import I18N
from lib.utils import Utils

logger = get_logger(__name__)
_ = I18N._


class MuseAppQt(FramelessWindowMixin, SmartMainWindow):
    """PySide6 main window for Muse with custom title bar.
    Callbacks are passed to internal modules via AppActions.
    UI-updating callbacks are marshalled to the main thread via signals so that worker
    threads (run_async, extension_manager) never touch Qt widgets directly.
    
    Inherits from SmartMainWindow for automatic geometry persistence.
    """

    # Signals for marshalling UI updates from worker threads to main thread
    _sig_track_text = Signal(object)
    _sig_next_up = Signal(str, bool)
    _sig_prior_track = Signal(str)
    _sig_spot_profile = Signal(str)
    _sig_upcoming_group = Signal(object, object)
    _sig_current_group = Signal(object, object, object, object)
    _sig_progress = Signal(int, float, float)
    _sig_extension_status = Signal(str)
    _sig_album_artwork = Signal(str)
    _sig_artwork_video_paused = Signal(bool)
    _sig_dj_persona = Signal(str)
    _sig_favorite_status = Signal(object)
    _sig_run_finished = Signal(object, object)
    _sig_shutdown = Signal()
    _sig_toast = Signal(str)
    _sig_start_playback = Signal(object)
    _sig_radio_suggestion = Signal(object)
    _sig_radio_title_changed = Signal(str)

    def __init__(self):
        # Initialize SmartMainWindow with geometry persistence enabled
        super().__init__(geometry_store=app_info_cache)
        # Set up frameless window with custom title bar
        self.setup_frameless_window(title=_(" Muse "), corner_radius=10)
        self.setWindowTitle(_(" Muse "))
        # Set icon in the custom title bar
        icon_path = resource_path("assets", "icon.png")
        if os.path.isfile(icon_path):
            title_bar = self.get_title_bar()
            if title_bar:
                title_bar.set_icon(icon_path)
        self.progress_bar: Optional[QProgressBar] = None
        self._cached_media_frame_handle = None
        self.job_queue = JobQueue("Playlist Runs")
        self.job_queue_preset_schedules = JobQueue("Preset Schedules")
        self.runner_app_config = self._load_info_cache()
        self.config_history_index = 0
        self.fullscreen = False
        self.current_run = Run(RunConfig(placeholder=True))
        self._is_playback_paused = False
        self._run_controls_active = False
        self._media_muted = False
        self._last_nonzero_volume = int(Globals.DEFAULT_VOLUME_THRESHOLD)
        self._effective_volume = int(Globals.DEFAULT_VOLUME_THRESHOLD)
        self._library_data: Optional[LibraryData] = None
        self._closing = False  # Guard for multiple on_closing calls
        self._active_run_token = None
        self._pending_resume_filepath: Optional[str] = None
        self._pending_resume_position_ms: int = 0
        self._pending_resume_skip_issued: bool = False
        # One run only: replay the saved session list without changing the
        # strategy control. Persisting PLAYLIST_CONFIG here leaves the next
        # launch with that strategy and no master config, which breaks
        # stream playback.
        self._resume_via_session_playlist: bool = False
        # So @require_password and dialogs (e.g. PasswordDialog) have a parent window
        self.master = self
        # Initialize media key handler
        self._media_key_handler = None

        self.app_actions = AppActions({
            "track_details_callback": self.update_track_text,
            "update_dj_persona_callback": self.update_dj_persona_callback,
            "update_next_up_callback": self.update_next_up_text,
            "update_prior_track_callback": self.update_previous_track_text,
            "update_spot_profile_topics_text": self.update_spot_profile_topics_text,
            "update_upcoming_group_callback": self.update_upcoming_group_text,
            "update_current_group_callback": self.update_current_group_text,
            "update_progress_callback": self.update_progress_bar,
            "update_extension_status": self.update_label_extension_status,
            "update_album_artwork": self.update_album_artwork,
            "set_album_artwork_video_paused": self.set_album_artwork_video_paused,
            "get_media_frame_handle": self.get_media_frame_handle,
            "start_play_callback": self.start_playback,
            "shutdown_callback": self._request_shutdown,
            "toast": self.toast,
            "_alert": self.alert,
            "update_playlist_state": self.update_playlist_state,
            "update_favorite_status": self.update_favorite_status,
            "get_current_track": self.get_current_track,
            "add_favorite": self.add_favorite,
            "open_track_details": self.open_track_details_window,
            "find_track": lambda search_query: self._find_track(search_query),
            "search_and_play": self.search_and_play,
            "update_directory_count": self.update_playback_info,
            "open_password_admin_window": self.open_password_admin_window,
            "set_playback_master_strategy": self.set_playback_master_strategy,
            "skip_to_track": self.skip_to_track,
            "delete_track": self.delete_track,
            "delete_album": self.delete_album,
            "seek_in_track": self.seek_in_track,
            "set_media_volume": self.set_media_volume,
            "get_media_volume": self.get_media_volume,
            "toggle_media_mute": self.toggle_media_mute,
            "is_media_muted": self.is_media_muted,
            "update_effective_volume": self.update_effective_volume,
            "show_radio_suggestion": self._sig_radio_suggestion.emit,
            "radio_station_title_changed": self._sig_radio_title_changed.emit,
        }, self)

        self._build_menus()
        self._build_central()
        self._apply_theme()

        self._run_debouncer = QtDebouncer(self, 0.4, self._run_impl)

        # Connect signals so UI updates from worker threads run on main thread
        self._sig_track_text.connect(self._do_update_track_text)
        self._sig_next_up.connect(self._do_update_next_up_text)
        self._sig_prior_track.connect(self._do_update_previous_track_text)
        self._sig_spot_profile.connect(self._do_update_spot_profile_topics_text)
        self._sig_upcoming_group.connect(self._do_update_upcoming_group_text)
        self._sig_current_group.connect(self._do_update_current_group_text)
        self._sig_progress.connect(self._do_update_progress_bar)
        self._sig_extension_status.connect(self._do_update_label_extension_status)
        self._sig_album_artwork.connect(self._do_update_album_artwork)
        self._sig_artwork_video_paused.connect(self._do_set_album_artwork_video_paused)
        self._sig_dj_persona.connect(self._do_update_dj_persona_callback)
        self._sig_favorite_status.connect(self._do_update_favorite_status)
        self._sig_run_finished.connect(self._on_run_finished)
        self._sig_shutdown.connect(self.on_closing)
        self._sig_toast.connect(self._do_toast)
        self._sig_start_playback.connect(lambda kwargs: self.start_playback(**kwargs))
        self._sig_radio_suggestion.connect(self._do_show_radio_suggestion)
        self._sig_radio_title_changed.connect(self._do_radio_title_changed)

        # Connect media frame overlay signals
        self.media_frame.seek_requested.connect(self.seek_in_track)
        self.media_frame.play_pause_requested.connect(self.pause)
        self.media_frame.volume_requested.connect(self.set_media_volume)
        self.media_frame.mute_requested.connect(self.toggle_media_mute)
        self.media_frame.set_volume_state(
            self.get_media_volume(), self.is_media_muted(), self._effective_volume
        )

        # Cache media frame handle on main thread so worker threads can use it without touching Qt
        QTimer.singleShot(0, self._cache_media_frame_handle)
        QTimer.singleShot(0, self._maybe_prompt_vlc_cache_fix)
        QTimer.singleShot(0, self._start_watchlist_service)

        # Enable media key handling
        self._setup_media_keys()
        self._setup_shortcuts()

        from muse.ui.blacklist_window import BlacklistWindow
        BlacklistWindow.set_blacklist()

        import platform
        if platform.system() == "Windows":
            try:
                from muse.utils.admin_utils import is_admin
                if not is_admin():
                    logger.debug("Application started without administrator privileges - audio device switching will be limited")
            except ImportError:
                pass

    def _build_menus(self):
        """Build menus and add them to the custom title bar."""
        # Hide the native menubar since we're using custom title bar menus
        native_menubar = self.menuBar()
        native_menubar.setVisible(False)
        native_menubar.setMaximumHeight(0)
        
        # Get the custom title bar
        title_bar = self.get_title_bar()
        if not title_bar:
            return
        
        # Define menus as (title, list of (action_text, callback, [shortcut]))
        # Use None for separators
        menu_definitions = [
            (_("File"), [
                (_("Open Library"), self.open_library_window),
                (_("Current Track Text"), self.open_text),
                None,  # separator
                (_("Exit"), self.quit),
            ]),
            (_("View"), [
                (_("Toggle Fullscreen"), self.toggle_fullscreen),
                (_("Toggle Theme"), self.toggle_theme),
                None,
                (_("Playlists"), self.open_playlist_window),
                (_("Favorites"), self.open_favorites_window),
                (_("History"), self.open_history_window),
                (_("Composers"), self.open_composers_window),
                (_("Forms"), self.open_forms_window),
                (_("Genres"), self.open_genres_window),
                (_("Artists"), self.open_artists_window),
                (_("Instruments"), self.open_instruments_window),
                (_("Personas"), self.open_personas_window),
                None,
                (_("Internet Radio"), self.open_network_media_window),
            ]),
            (_("Tools"), [
                (_("Search"), self.open_search_window),
                (_("Schedules"), self.open_schedules_window),
                (_("Extensions"), self.open_extensions_window),
                (_("Last.fm Library"), self.open_lastfm_window),
                (_("Blacklist"), self.open_blacklist_window),
                (_("Weather"), self.open_weather_window),
                (_("Text to Speech"), self.open_tts_window),
                (_("Timer"), self.open_timer_window),
                (_("Audio Devices"), self.open_audio_device_window),
                None,
                (_("Configuration"), self.open_configuration_window),
                (_("Security Configuration"), self.open_password_admin_window, "Ctrl+P"),
            ]),
        ]
        
        title_bar.add_menus(menu_definitions)

    def _build_central(self):
        grip_size = getattr(self, '_frameless_grip_size', 8)
        
        # Outer widget for translucent background (needed for rounded corners)
        outer_widget = QWidget()
        outer_widget.setObjectName("transparentOuter")
        outer_widget.setAttribute(Qt.WA_TranslucentBackground)
        self.setCentralWidget(outer_widget)
        outer_layout = QVBoxLayout(outer_widget)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)
        
        # Main container frame with rounded corners
        self._main_frame = QFrame()
        self._main_frame.setObjectName("mainFrame")
        outer_layout.addWidget(self._main_frame)
        
        root_layout = QVBoxLayout(self._main_frame)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        
        # Add the custom title bar at the top
        title_bar = self.get_title_bar()
        if title_bar:
            root_layout.addWidget(title_bar)
        
        # Content area below title bar
        content_widget = QWidget()
        content_widget.setObjectName("contentArea")
        main_layout = QHBoxLayout(content_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        
        root_layout.addWidget(content_widget)
        
        # Install resize handler for edge resizing
        self._resize_handler = WindowResizeHandler(self, grip_size)

        sidebar = QWidget()
        sidebar.setFixedWidth(380)
        sidebar.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        sidebar_layout = QGridLayout(sidebar)
        row = 0

        def add_spacer(height=15):
            nonlocal row
            spacer = QWidget(self)
            spacer.setFixedHeight(height)
            sidebar_layout.addWidget(spacer, row, 0, 1, 3)
            row += 1

        def add_label(text, colspan=3):
            nonlocal row
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            # Prevent layout from shrinking label width on height-for-width passes,
            # which would make the first line full-width but subsequent lines narrow.
            lbl.setMinimumWidth(380)
            lbl.setMaximumWidth(380)
            lbl.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
            sidebar_layout.addWidget(lbl, row, 0, 1, colspan)
            row += 1
            return lbl

        # Top breathing room above sidebar content.
        add_spacer()

        self.label_playback_info = add_label("")
        self.label_dj_persona = add_label(_("DJ"))
        self.label_title_text = add_label(_("Title"))
        self.label_album_text = add_label(_("Album"))
        self.label_artist_text = add_label(_("Artist"))
        self.label_composer_text = add_label(_("Composer"))
        self.label_year_text = add_label(_("Year"))
        self.label_current_group = add_label(_("Current Group"))
        self.label_next_up = add_label(_("Next Up"))
        self.label_previous_title = add_label(_("Prior Track"))
        self.label_upcoming_group = add_label(_("Upcoming Group"))
        self.label_muse = add_label(_("Spot Details"))
        self.label_extension_status = add_label(_("Extension Status"))
        add_spacer()

        self.label_volume = QLabel(_("Volume"))
        sidebar_layout.addWidget(self.label_volume, row, 0)
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(int(Globals.DEFAULT_VOLUME_THRESHOLD))
        volume_tooltip = _(
            "Base volume input. Actual output may vary per track due to normalization; "
            "see the media overlay number for resolved output volume."
        )
        self.label_volume.setToolTip(volume_tooltip)
        self.volume_slider.setToolTip(volume_tooltip)
        self.volume_slider.valueChanged.connect(self.set_volume)
        sidebar_layout.addWidget(self.volume_slider, row, 1, 1, 2)
        row += 1

        self._progress_bar_row = row
        row += 1
        add_spacer()

        self._controls_frame = QFrame(self)
        self._controls_frame.setObjectName("transportControlsFrame")
        controls_layout = QGridLayout(self._controls_frame)
        self._controls_layout = controls_layout
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setHorizontalSpacing(8)
        controls_layout.setVerticalSpacing(6)
        controls_layout.setColumnStretch(0, 1)
        controls_layout.setColumnStretch(1, 1)

        self.run_btn = QPushButton(_("Play"))
        self.run_btn.clicked.connect(self._toggle_play_pause)
        self.run_btn.setObjectName("primaryTransportButton")
        controls_layout.addWidget(self.run_btn, 0, 0)

        self.cancel_btn = QPushButton(_("Stop"))
        self.cancel_btn.clicked.connect(lambda: self.cancel())
        controls_layout.addWidget(self.cancel_btn, 0, 1)

        self.next_btn = QPushButton(_("Next"))
        self.next_btn.clicked.connect(lambda: self.next())
        controls_layout.addWidget(self.next_btn, 1, 0)

        self.next_grouping_btn = QPushButton(_("Next Grouping"))
        self.next_grouping_btn.clicked.connect(lambda: self.next_grouping())
        controls_layout.addWidget(self.next_grouping_btn, 1, 1)

        self.playlists_btn = QPushButton(_("Playlists"))
        self.playlists_btn.clicked.connect(self.open_playlist_window)
        controls_layout.addWidget(self.playlists_btn, 2, 0)

        self.continue_session_btn = QPushButton(_("Continue Session"))
        self.continue_session_btn.clicked.connect(self.continue_last_session)
        controls_layout.addWidget(self.continue_session_btn, 2, 1)

        self.previous_track_btn = QPushButton(_("Previous Track"))
        self.previous_track_btn.clicked.connect(self.play_previous_track)
        self.previous_track_btn.setEnabled(False)
        self.previous_track_btn.setVisible(False)
        controls_layout.addWidget(self.previous_track_btn, 2, 1)

        self._sort_config_btn = QPushButton(_("Sorting Options"))
        self._sort_config_btn.clicked.connect(self._open_sort_config_override)
        controls_layout.addWidget(self._sort_config_btn, 3, 0)
        self._sort_config_label = QLabel(
            _("(custom)") if PlaybackStateManager.get_override_sort_config() else _("(defaults)")
        )
        self._sort_config_label.setAlignment(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
        controls_layout.addWidget(self._sort_config_label, 3, 1)

        sidebar_layout.addWidget(self._controls_frame, row, 0, 1, 3)
        row += 1

        self.shutdown_after_track_btn = QPushButton(_("Shutdown After Current Track"))
        self.shutdown_after_track_btn.clicked.connect(self.toggle_shutdown_after_track)
        sidebar_layout.addWidget(self.shutdown_after_track_btn, row, 0, 1, 3)
        row += 1
        add_spacer()

        self.label_delay = QLabel(_("Delay Seconds"))
        sidebar_layout.addWidget(self.label_delay, row, 0)
        self.delay_combo = QComboBox()
        self.delay_combo.addItems([str(i) for i in range(101)])
        self.delay_combo.setCurrentText(str(self.runner_app_config.delay_time_seconds))
        self.delay_combo.currentTextChanged.connect(self.set_delay)
        sidebar_layout.addWidget(self.delay_combo, row, 1, 1, 2)
        row += 1

        self.label_playlist_strategy = QLabel(_("Playlist"))
        sidebar_layout.addWidget(self.label_playlist_strategy, row, 0)
        self.playlist_strategy_combo = QComboBox()
        self.playlist_strategy_combo.addItems(PlaybackMasterStrategy.get_translated_names())
        self.playlist_strategy_combo.setCurrentText(PlaybackMasterStrategy.get(self.runner_app_config.playback_master_strategy).get_translation())
        self.playlist_strategy_combo.currentTextChanged.connect(self.set_playback_master_strategy)
        sidebar_layout.addWidget(self.playlist_strategy_combo, row, 1, 1, 2)
        row += 1

        self.label_sort_type = QLabel(_("Playlist Sort"))
        sidebar_layout.addWidget(self.label_sort_type, row, 0)
        self.sort_type_combo = QComboBox()
        self.sort_type_combo.addItems(PlaylistSortType.get_translated_names())
        self.sort_type_combo.setCurrentText(PlaylistSortType.get(self.runner_app_config.workflow_type).get_translation())
        self.sort_type_combo.currentTextChanged.connect(self.set_playlist_sort_type)
        sidebar_layout.addWidget(self.sort_type_combo, row, 1, 1, 2)
        self._sort_type_resolved_label = QLabel("", self)
        sidebar_layout.addWidget(self._sort_type_resolved_label, row, 1, 1, 2)
        row += 1
        self._update_sort_type_display()

        add_spacer()
        self.favorite_check = QCheckBox(_("Favorite"))
        self.favorite_check.stateChanged.connect(self.set_favorite)
        sidebar_layout.addWidget(self.favorite_check, row, 0)
        self.favorites_btn = QPushButton(_("Favorites"))
        self.favorites_btn.clicked.connect(self.open_favorites_window)
        sidebar_layout.addWidget(self.favorites_btn, row, 1, 1, 2)
        row += 1

        self.rescan_check = QCheckBox(_("Rescan Library"))
        self.rescan_check.setChecked(self.runner_app_config.rescan)
        sidebar_layout.addWidget(self.rescan_check, row, 0, 1, 3)
        row += 1

        self.muse_check = QCheckBox(_("Muse"))
        self.muse_check.setChecked(self.runner_app_config.muse)
        self.muse_check.stateChanged.connect(self.set_muse)
        sidebar_layout.addWidget(self.muse_check, row, 0, 1, 3)
        row += 1

        self.extend_check = QCheckBox(_("Extension"))
        self.extend_check.setChecked(self.runner_app_config.extend)
        self.extend_check.stateChanged.connect(self.set_extend)
        sidebar_layout.addWidget(self.extend_check, row, 0, 1, 3)
        row += 1

        self.track_splitting_check = QCheckBox(_("Enable track splitting"))
        self.track_splitting_check.setChecked(self.runner_app_config.enable_long_track_splitting)
        self.track_splitting_check.stateChanged.connect(self.set_track_splitting)
        sidebar_layout.addWidget(self.track_splitting_check, row, 0, 1, 3)
        row += 1

        self.use_system_language_check = QCheckBox(_("Use system language for all topics"))
        self.use_system_language_check.setChecked(self.runner_app_config.use_system_lang_for_all_topics)
        self.use_system_language_check.stateChanged.connect(self.set_use_system_language)
        sidebar_layout.addWidget(self.use_system_language_check, row, 0, 1, 3)
        row += 1

        sidebar_layout.setRowStretch(row, 1)

        # Prevent sidebar widgets from capturing keyboard focus so that
        # stray key presses (e.g. Return) don't accidentally activate buttons.
        for widget in sidebar.findChildren(QPushButton):
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for widget in sidebar.findChildren(QCheckBox):
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for widget in sidebar.findChildren(QComboBox):
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for widget in sidebar.findChildren(QSlider):
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._refresh_transport_controls_ui()

        main_layout.addWidget(sidebar)
        self.sidebar = sidebar
        self._sidebar_layout = sidebar_layout

        self.media_frame = MediaFrame(self, fill_canvas=True)
        main_layout.addWidget(self.media_frame, 1)

    def _apply_theme(self):
        is_dark = AppStyle.IS_DEFAULT_THEME
        # Combine base stylesheet with frameless window styling
        stylesheet = AppStyle.get_stylesheet() + AppStyle.get_frameless_stylesheet(is_dark)
        self.setStyleSheet(stylesheet)
        self.media_frame.set_background_color(AppStyle.MEDIA_BG if is_dark else AppStyle.LIGHT_MEDIA_BG)
        # Apply theme to custom title bar
        self.apply_frameless_theme(is_dark)

    def _load_info_cache(self):
        try:
            PersistentDataManager.load()
            self.config_history_index = app_info_cache.get("config_history_index", default_val=0)
            return app_info_cache.get_history_latest()
        except Exception as e:
            logger.error(e)
            return RunnerAppConfig()

    def closeEvent(self, event):
        """Handle window close - save state, cleanup, then let SmartMainWindow save geometry."""
        if self._closing:
            event.accept()
            return
        self._closing = True
        
        # Save application state (config, etc.) - not geometry, SmartMainWindow handles that
        self._save_app_state()
        
        # Call parent closeEvent to save window geometry via SmartMainWindow
        super().closeEvent(event)
        
        # Final cleanup after geometry is saved
        self._final_cleanup()

    def _request_shutdown(self):
        """Request shutdown via signal to ensure it runs on the main thread."""
        self._sig_shutdown.emit()

    def on_closing(self):
        """Legacy method for programmatic shutdown. Triggers close event."""
        if self._closing:
            return
        self.close()  # This will trigger closeEvent

    def _save_app_state(self):
        """Save application state (config, history, etc.) - called during close."""
        from muse.ui.blacklist_window import BlacklistWindow
        BlacklistWindow.store_blacklist()
        
        # Stop media key handler if it was started
        if self._media_key_handler is not None:
            self._media_key_handler.stop()
        
        # Save app config (not geometry - SmartMainWindow handles that)
        self.store_info_cache()

    def _start_watchlist_service(self) -> None:
        try:
            from muse.core.radio_watchlist import watchlist_service
            watchlist_service.start(self.app_actions)
        except Exception:
            pass

    def _final_cleanup(self):
        """Final cleanup after all state is saved."""
        try:
            from muse.core.radio_watchlist import watchlist_service
            watchlist_service.stop()
        except Exception:
            pass
        app_info_cache.wipe_instance()
        FFmpegHandler.cleanup_cache()
        TempDir.cleanup()
        from muse.tts.tts_runner import TextToSpeechRunner
        TextToSpeechRunner.cleanup_orphaned_output_files()

    def _save_playback_session(self) -> None:
        """Snapshot the active playlist and in-track position to app_info_cache."""
        from datetime import datetime
        from muse.core.playback_session import PlaybackSession, PlaybackSessionStore

        active = PlaybackStateManager.get_active_config()
        if active is None:
            return
        current_track = active.current_track()
        if current_track is None or not current_track.filepath:
            return

        resolved_tracks: list = []
        descriptor = None
        for pc in active.playback_configs:
            resolved_tracks.extend(
                t.filepath for t in pc.get_list().sorted_tracks if t.filepath
            )
            if descriptor is None:
                pd = getattr(pc, "playlist_descriptor", None)
                if pd is not None:
                    descriptor = pd.to_dict()

        if not resolved_tracks:
            return

        position_ms = 0
        try:
            if self.current_run and self.current_run.is_started:
                position_ms = max(0, self.current_run.get_playback().vlc_media_player.get_time())
        except Exception:
            pass

        session = PlaybackSession(
            resolved_tracks=resolved_tracks,
            current_track_filepath=current_track.filepath,
            position_ms=position_ms,
            descriptor=descriptor,
            saved_at=datetime.now().isoformat(),
        )
        PlaybackSessionStore.save(session)
        if descriptor is not None:
            PlaybackSessionStore.push_recent_descriptor(descriptor)
        logger.debug("Saved playback session: %s at %dms", current_track.filepath, position_ms)

    def continue_last_session(self) -> None:
        """Restore the last saved playback session."""
        from muse.core.playback_config import PlaybackConfig
        from muse.core.playback_config_master import PlaybackConfigMaster
        from muse.core.playlist_descriptor import PlaylistDescriptor
        from muse.core.playback_session import PlaybackSessionStore
        from muse.utils.globals import PlaylistSortType

        session = PlaybackSessionStore.load()
        if not session or not session.resolved_tracks:
            qt_alert(self, _("No Session"), _("No previous session found to continue."), "showinfo")
            return

        pd = PlaylistDescriptor(
            name=_("Last Session"),
            track_filepaths=session.resolved_tracks,
            sort_type=PlaylistSortType.SEQUENCE,
        )
        pc = PlaybackConfig.from_playlist_descriptor(pd, self.library_data.data_callbacks)
        master = PlaybackConfigMaster([pc])
        PlaybackStateManager.set_master_config(master)
        self._resume_via_session_playlist = True

        self._pending_resume_filepath = session.current_track_filepath
        self._pending_resume_position_ms = session.position_ms
        self._pending_resume_skip_issued = False

        override_scheduled = self.current_run is not None and not self.current_run.is_placeholder()
        self.run(override_scheduled=override_scheduled)

    def store_info_cache(self):
        """Save application config to cache. Geometry is handled by SmartMainWindow."""
        if self.runner_app_config is not None:
            if app_info_cache.set_history(self.runner_app_config):
                if self.config_history_index > 0:
                    self.config_history_index -= 1
        app_info_cache.set("config_history_index", self.config_history_index)
        self._save_playback_session()
        # Note: Window geometry is saved by SmartMainWindow.closeEvent()
        PersistentDataManager.store()

    def quit(self):
        if qt_alert(self, _("Confirm Quit"), _("Would you like to quit the application?"), "askokcancel"):
            logger.info(_("Exiting application"))
            self.close()  # Triggers closeEvent which handles everything

    def alert(self, title: str, message: str, kind: str = "info", severity: str = "normal", master: Optional[object] = None):
        parent = master if master is not None else self
        if isinstance(parent, QWidget):
            return qt_alert(parent, title, message, kind)
        return qt_alert(self, title, message, kind)

    def handle_error(self, error_text, title=None, kind="error"):
        traceback.print_exc()
        if title is None:
            title = _("Error")
        self.alert(title, error_text, kind=kind)

    def set_delay(self, _value=None):
        self.runner_app_config.delay_time_seconds = self.delay_combo.currentText()
        Globals.set_delay(int(self.runner_app_config.delay_time_seconds))

    def set_playback_master_strategy(self, event=None):
        if isinstance(event, PlaybackMasterStrategy):
            strategy = event
            self.playlist_strategy_combo.blockSignals(True)
            self.playlist_strategy_combo.setCurrentText(strategy.get_translation())
            self.playlist_strategy_combo.blockSignals(False)
        else:
            strategy_text = self.playlist_strategy_combo.currentText()
            strategy = PlaybackMasterStrategy.get_from_translation(strategy_text)
        self.runner_app_config.playback_master_strategy = strategy.value
        self._update_sort_type_display()
        if strategy == PlaybackMasterStrategy.PLAYLIST_CONFIG:
            master = PlaybackStateManager.get_master_config()
            if not master or not master.playback_configs:
                self.open_playlist_window()

    def set_volume(self, _value=None):
        current_volume = int(self.volume_slider.value())
        self.runner_app_config.volume = current_volume
        Globals.set_volume(int(self.runner_app_config.volume))
        if current_volume > 0:
            self._last_nonzero_volume = current_volume
            self._media_muted = False
        else:
            self._media_muted = True
        try:
            if self.current_run is not None and not self.current_run.is_complete and self.current_run.get_playback() is not None:
                self.current_run.get_playback().set_volume()
        except RuntimeError:
            pass
        self.media_frame.set_volume_state(self.get_media_volume(), self.is_media_muted(), self._effective_volume)

    def set_media_volume(self, volume: int):
        bounded = max(0, min(int(volume), 100))
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(bounded)
        self.volume_slider.blockSignals(False)
        self.set_volume()

    def get_media_volume(self) -> int:
        return int(self.volume_slider.value())

    def toggle_media_mute(self):
        if self._media_muted or self.get_media_volume() == 0:
            restore = self._last_nonzero_volume if self._last_nonzero_volume > 0 else 60
            self.set_media_volume(restore)
            self._media_muted = False
        else:
            current = self.get_media_volume()
            if current > 0:
                self._last_nonzero_volume = current
            self.set_media_volume(0)
            self._media_muted = True
        self.media_frame.set_volume_state(self.get_media_volume(), self.is_media_muted(), self._effective_volume)

    def is_media_muted(self) -> bool:
        return self._media_muted or self.get_media_volume() == 0

    def update_effective_volume(self, resolved_volume: int):
        self._effective_volume = max(0, min(int(resolved_volume), 100))
        self.media_frame.set_volume_state(self.get_media_volume(), self.is_media_muted(), self._effective_volume)

    def set_playlist_sort_type(self, _value=None):
        sort_text = self.sort_type_combo.currentText()
        self.runner_app_config.workflow_type = PlaylistSortType.get_from_translation(sort_text).value

    def _update_sort_type_display(self):
        """Show the combo when ALL_MUSIC, or a resolved label when PLAYLIST_CONFIG."""
        strategy = PlaybackMasterStrategy.get(self.runner_app_config.playback_master_strategy)
        is_playlist_config = strategy == PlaybackMasterStrategy.PLAYLIST_CONFIG
        self.sort_type_combo.setVisible(not is_playlist_config)
        self._sort_type_resolved_label.setVisible(is_playlist_config)
        if is_playlist_config:
            self._sort_type_resolved_label.setText(self._resolve_master_sort_label())

    def _resolve_master_sort_label(self) -> str:
        master = PlaybackStateManager.get_master_config()
        if not master or not master.playback_configs:
            return _("(no playlist configured)")
        sort_types = {pc.type for pc in master.playback_configs}
        if len(sort_types) == 1:
            return next(iter(sort_types)).get_translation()
        return _("(see playlist window)")

    def set_favorite(self, _state=None):
        favorited = self.favorite_check.isChecked()
        current_track = self.get_current_track()
        if current_track is not None:
            from muse.ui.favorites_window import FavoritesWindow
            FavoritesWindow.set_favorite(current_track, favorited)

    def set_muse(self, _state=None):
        self.runner_app_config.muse = self.muse_check.isChecked()

    def set_extend(self, _state=None):
        self.runner_app_config.extend = self.extend_check.isChecked()

    def set_track_splitting(self, _state=None):
        self.runner_app_config.enable_long_track_splitting = self.track_splitting_check.isChecked()

    def set_use_system_language(self, _state=None):
        self.runner_app_config.use_system_lang_for_all_topics = self.use_system_language_check.isChecked()

    def _open_sort_config_override(self):
        from muse.ui.sort_config_window import SortConfigWindow
        dlg = SortConfigWindow(
            self,
            sort_config=PlaybackStateManager.get_override_sort_config(),
            is_override=True,
        )
        if dlg.exec() == SortConfigWindow.DialogCode.Accepted:
            result = dlg.get_result()
            if result is not None and result.is_default():
                result = None
            PlaybackStateManager.set_override_sort_config(result)
            self._sort_config_label.setText(
                _("(custom)") if result else _("(defaults)")
            )
            self.store_info_cache()

    def set_widgets_from_config(self):
        if self.runner_app_config is None:
            return
        self.sort_type_combo.setCurrentText(PlaylistSortType[self.runner_app_config.workflow_type].get_translation())
        self.delay_combo.setCurrentText(str(self.runner_app_config.delay_time_seconds))
        self.rescan_check.setChecked(self.runner_app_config.rescan)
        self.muse_check.setChecked(self.runner_app_config.muse)
        self.volume_slider.setValue(int(self.runner_app_config.volume))
        if int(self.runner_app_config.volume) > 0:
            self._last_nonzero_volume = int(self.runner_app_config.volume)
            self._media_muted = False
        else:
            self._media_muted = True
        self.media_frame.set_volume_state(self.get_media_volume(), self.is_media_muted(), self._effective_volume)

    def get_args(self, track=None, search_query=None):
        self.store_info_cache()
        self.set_delay()
        args = RunConfig()
        args.playlist_sort_type = PlaylistSortType.get_from_translation(self.sort_type_combo.currentText())
        args.playback_master_strategy = self._strategy_for_this_run()
        args.total = -1
        args.is_all_tracks, args.directories = self.get_directories()
        args.rescan = self.rescan_check.isChecked()
        # Uncheck "Rescan Library" after reading the value so that subsequent
        # runs do not rescan again.
        if args.rescan:
            self.rescan_check.setChecked(False)
        args.muse = self.muse_check.isChecked()
        args.extend = self.extend_check.isChecked()
        args.track = track
        args.search_query = search_query
        args.enable_long_track_splitting = self.track_splitting_check.isChecked()
        args.use_system_language_for_all_topics = self.use_system_language_check.isChecked()
        # check_entire_playlist is now managed via SortConfig override on PlaybackStateManager
        args_copy = deepcopy(args)
        return args, args_copy

    def _strategy_for_this_run(self):
        """Strategy for the run about to start.

        Continuing a session replays its track list once, without switching
        the control off All Music. A saved Playlist Config with no master
        playlist is the state left behind by that switch: fall back to All
        Music so a later stream still starts.
        """
        resume_session = self._resume_via_session_playlist
        self._resume_via_session_playlist = False
        selected = PlaybackMasterStrategy.get_from_translation(
            self.playlist_strategy_combo.currentText()
        )
        master = PlaybackStateManager.get_master_config()
        has_master = master is not None and bool(master.playback_configs)
        if resume_session and has_master:
            return PlaybackMasterStrategy.PLAYLIST_CONFIG
        if selected == PlaybackMasterStrategy.PLAYLIST_CONFIG and not has_master:
            self.set_playback_master_strategy(PlaybackMasterStrategy.ALL_MUSIC)
            self.store_info_cache()
            return PlaybackMasterStrategy.ALL_MUSIC
        return selected

    def get_directories(self):
        selection = self.playlist_strategy_combo.currentText()
        strategy = PlaybackMasterStrategy.get_from_translation(selection)
        all_dirs = config.get_subdirectories()
        if strategy == PlaybackMasterStrategy.ALL_MUSIC:
            return True, list(all_dirs.keys())
        directories = []
        for full_path, key in all_dirs.items():
            if key == selection:
                directories.append(full_path)
                break
        return False, directories

    def destroy_progress_bar(self):
        if self.progress_bar is not None:
            self._sidebar_layout.removeWidget(self.progress_bar)
            self.progress_bar.deleteLater()
            self.progress_bar = None

    def _refresh_session_buttons(self):
        """Swap Continue Session / Previous Track based on whether a run is active."""
        active = self._run_controls_active
        self.continue_session_btn.setVisible(not active)
        self.previous_track_btn.setVisible(active)
        if active and self.current_run:
            current_track = self.get_current_track()
            is_stream = current_track and current_track.is_stream()
            self.previous_track_btn.setEnabled(
                self.current_run.has_previous_track() and not is_stream
            )

    def _get_current_track(self):
        try:
            current_track = (
                self.current_run.get_current_track()
                if self.current_run.is_started else None
            )
        except (RuntimeError, AttributeError):
            current_track = None
        return current_track

    def _show_progress_widgets(self):
        """Ensure the sidebar progress/cancel widgets are visible for an active run."""
        self._run_controls_active = True
        self.destroy_progress_bar()
        self.progress_bar = QProgressBar()
        self.progress_bar.setMaximum(100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        if hasattr(self, "_sidebar_layout") and hasattr(self, "_progress_bar_row"):
            self._sidebar_layout.addWidget(self.progress_bar, self._progress_bar_row, 0, 1, 3)
        self.progress_bar.show()
        self._refresh_transport_controls_ui()
        self._refresh_session_buttons()

    def _hide_progress_widgets(self):
        """Hide sidebar progress/cancel widgets when no active run is shown."""
        self._run_controls_active = False
        self.destroy_progress_bar()
        self._refresh_transport_controls_ui()
        self._refresh_session_buttons()

    def run(self, event=None, track=None, override_scheduled=False, search_query=None):
        """Debounced entry point: schedules a single run after a short quiet period."""
        self._run_debouncer.schedule(event=event, track=track, override_scheduled=override_scheduled,
                                     search_query=search_query)

    def _run_impl(self, event=None, track=None, override_scheduled=False, search_query=None):
        args, args_copy = self.get_args(track=track, search_query=search_query)
        self.update_playback_info(args.directories)
        try:
            from muse.utils.audio_device_manager import AudioDeviceManager
            AudioDeviceManager().check_and_apply_settings(app_actions=self.app_actions)
        except (ImportError, Exception) as e:
            if isinstance(e, ImportError):
                logger.debug("Audio device management not available (pycaw not installed)")
            else:
                logger.error(_("Error checking audio device settings: {0}").format(e))
        try:
            args.validate()
        except Exception as e:
            if not qt_alert(self, _("Confirm Run"), str(e) + "\n\n" + _("Are you sure you want to proceed?"), "askokcancel"):
                return
        if override_scheduled:
            self.cancel()
            # Override mode means "replace queued requests with this one".
            self.job_queue.clear_pending()
            time.sleep(2)

        def run_async(a, run_token):
            try:
                self.current_run = Run(a, app_actions=self.app_actions)
                self.current_run.execute()
            finally:
                self.job_queue.job_running = False
                next_args = self.job_queue.take()
                self._sig_run_finished.emit(next_args, run_token)

        if self.job_queue.has_pending():
            self.job_queue.add(args)
        else:
            run_token = time.time_ns()
            self._active_run_token = run_token
            self.runner_app_config.set_from_run_config(args_copy)
            self._set_playback_paused_ui(False)
            # Create progress/cancel widgets on main thread before starting worker.
            self._show_progress_widgets()
            self.job_queue.job_running = True
            Utils.start_thread(run_async, use_asyncio=False, args=[args, run_token])

    def start_playback(self, track=None, playlist_sort_type=None, rescan=None,
                        use_all_music=False, search_query=None):
        # Reached through app_actions from worker threads too (the radio
        # watch-list polls on its own threads), and this sets widget state, so
        # such calls are re-delivered on the UI thread.
        if threading.current_thread() is not threading.main_thread():
            self._sig_start_playback.emit(dict(
                track=track, playlist_sort_type=playlist_sort_type, rescan=rescan,
                use_all_music=use_all_music, search_query=search_query,
            ))
            return
        if use_all_music:
            self.set_playback_master_strategy(PlaybackMasterStrategy.ALL_MUSIC)
        if playlist_sort_type is not None:
            self.sort_type_combo.setCurrentText(playlist_sort_type.get_translation())
        if rescan is not None:
            self.rescan_check.setChecked(rescan)
        override_scheduled = self.current_run is not None and not self.current_run.is_placeholder()
        self.run(track=track, override_scheduled=override_scheduled, search_query=search_query)

    def _on_run_finished(self, next_args, run_token):
        """Slot: run finished (called on main thread). Hide cancel, destroy progress bar, optionally start next."""
        if run_token != self._active_run_token:
            # Ignore stale finish events from a previously cancelled/replaced run.
            return
        self._hide_progress_widgets()
        if next_args:
            self._set_playback_paused_ui(False)
            self._show_progress_widgets()
            self.job_queue.job_running = True
            Utils.start_thread(
                lambda: self._run_async_next(next_args, run_token),
                use_asyncio=False,
            )
        else:
            self.media_frame.on_playback_stopped()
            self._set_playback_paused_ui(False)

    def _run_async_next(self, next_args, run_token):
        """Worker for chained run (same as run_async body, no progress bar creation)."""
        try:
            self.current_run = Run(next_args, app_actions=self.app_actions)
            self.current_run.execute()
        finally:
            self.job_queue.job_running = False
            next_args = self.job_queue.take()
            self._sig_run_finished.emit(next_args, run_token)

    def update_progress_bar(self, progress, elapsed_time, total_duration):
        self._sig_progress.emit(int(progress), float(elapsed_time), float(total_duration))

    def _do_update_progress_bar(self, progress, elapsed_time, total_duration):
        if self.progress_bar is not None:
            if total_duration <= 0:
                if self.progress_bar.maximum() != 100:
                    self.progress_bar.setRange(0, 100)
                self.progress_bar.setValue(100)  # static full bar for live streams
            else:
                self.progress_bar.setRange(0, 100)
                self.progress_bar.setValue(progress)
        # Pass -1 as duration sentinel for live streams so the overlay shows "LIVE".
        current_track = self._get_current_track()
        is_live = current_track and current_track.is_stream()
        display_duration = -1 if is_live else int(total_duration)
        self.media_frame.update_playback_progress(int(elapsed_time), display_duration)
        self._apply_pending_resume()
        QApplication.processEvents()

    def _apply_pending_resume(self) -> None:
        """On the first progress tick after a Continue Session, seek to saved position."""
        if not self._pending_resume_filepath:
            return
        current = self.get_current_track()
        if current is None:
            return
        if current.filepath == self._pending_resume_filepath:
            if self._pending_resume_position_ms > 0:
                self.seek_in_track(self._pending_resume_position_ms)
            self._pending_resume_filepath = None
            self._pending_resume_position_ms = 0
            self._pending_resume_skip_issued = False
        elif not self._pending_resume_skip_issued:
            self.skip_to_track(self._pending_resume_filepath)
            self._pending_resume_skip_issued = True

    def next(self, event=None):
        if not self.current_run.is_started:
            self.run()
        else:
            self.current_run.next()

    def skip_to_track(self, filepath):
        if self.current_run.is_started:
            self.current_run.skip_to_track(filepath)

    def _skip_playback_if_doomed(self, is_doomed) -> None:
        """Advance past the current track when it is about to be deleted, so the
        player never tries to read a file that no longer exists."""
        current = self.get_current_track()
        if current is None or not is_doomed(getattr(current, "filepath", "") or ""):
            return
        if self.current_run and self.current_run.is_started:
            self.current_run.next()

    def _purge_from_active_playlist(self, is_doomed) -> None:
        """Drop deleted tracks from the running playlist so their slots are never revisited."""
        try:
            playlist = (
                self.current_run.get_playback()._playback_config.get_list()
                if self.current_run and not self.current_run.is_complete
                else None
            )
            if playlist:
                for t in list(playlist.sorted_tracks):
                    if is_doomed(t.filepath):
                        playlist.sorted_tracks.remove(t)
        except Exception:
            pass

    @require_password(ProtectedActions.DELETE_MEDIA)
    def delete_track(self, filepath: str) -> bool:
        """Delete a track file from disk and purge it from every cache.

        Returns True on success, False if the file could not be removed.
        """
        import os as _os
        from muse.utils.filepath_update import propagate_file_delete

        def is_doomed(path: str) -> bool:
            return _os.path.normpath(path) == _os.path.normpath(filepath)

        self._skip_playback_if_doomed(is_doomed)

        try:
            _os.remove(filepath)
        except OSError as exc:
            self.alert(_("Delete Failed"), str(exc), kind="error")
            return False

        propagate_file_delete(filepath)
        self._purge_from_active_playlist(is_doomed)
        return True

    @require_password(ProtectedActions.DELETE_MEDIA)
    def delete_album(self, album_dir: str) -> bool:
        """Delete an album folder and everything inside it, then purge every cache.

        An album is its containing folder, matching how renaming an album folder
        already works, so any non-audio files sitting in it (cover art, logs) go
        with it.  Returns True on success, False if the folder could not be removed.
        """
        import shutil
        from muse.utils.filepath_update import propagate_directory_delete
        from lib.path_move import path_is_under

        # A track sitting directly in a library root would make that root the
        # "album folder"; deleting it would take the whole library with it.
        for root in config.directories:
            if path_is_under(album_dir, root):
                self.alert(
                    _("Delete Failed"),
                    _("This folder is a library directory, or contains one, "
                      "so it cannot be deleted here."),
                    kind="error",
                )
                return False

        def is_doomed(path: str) -> bool:
            return path_is_under(album_dir, path)

        self._skip_playback_if_doomed(is_doomed)

        try:
            shutil.rmtree(album_dir)
        except OSError as exc:
            self.alert(_("Delete Failed"), str(exc), kind="error")
            return False

        propagate_directory_delete(album_dir)
        self._purge_from_active_playlist(is_doomed)
        return True

    def seek_in_track(self, position_ms):
        try:
            if self.current_run.is_started:
                self.current_run.seek_in_track(position_ms)
        except RuntimeError:
            pass

    def next_grouping(self, event=None):
        if not self.current_run.is_started:
            self.run()
        else:
            self.current_run.next_grouping()

    def pause(self, event=None):
        self.current_run.pause()
        self._set_playback_paused_ui(not self._is_playback_paused)

    def play_previous_track(self, event=None):
        """Skip back to the track that played immediately before the current one."""
        track = self.current_run.get_previous_track()
        if track is None:
            return
        if not os.path.exists(track.filepath):
            self.alert(_("Previous Track"), _("Previous track file no longer exists."), kind="info")
            return
        self.skip_to_track(track.filepath)

    def previous(self, event=None):
        self.play_previous_track()

    def cancel(self, event=None):
        self.current_run.cancel()
        self._hide_progress_widgets()
        self.media_frame.on_playback_stopped()
        self._set_playback_paused_ui(False)

    def toggle_shutdown_after_track(self):
        """Toggle the 'shutdown after current track' mode."""
        run_context = self.current_run._run_context
        if run_context.shutdown_after_track:
            # Cancel the scheduled shutdown
            run_context.set_shutdown_after_track(False)
            self.shutdown_after_track_btn.setText(_("Shutdown After Current Track"))
        else:
            # Confirm before scheduling shutdown
            confirmed = self.alert(
                _("Confirm Shutdown"),
                _("Are you sure you want to shutdown after the current track finishes?"),
                kind="askyesno"
            )
            if confirmed:
                # Schedule shutdown after current track
                run_context.set_shutdown_after_track(True)
                self.shutdown_after_track_btn.setText(_("Cancel Scheduled Shutdown"))

    def update_track_text(self, audio_track):
        self._sig_track_text.emit(audio_track)

    def _do_update_track_text(self, audio_track):
        if isinstance(audio_track, str):
            title_text, album_text, artist_text, composer_text, year_text = audio_track, "", "", "", ""
        else:
            title_text = _("Track: ") + audio_track.title
            album_text = (_("Album: ") + audio_track.album) if audio_track.album else ""
            artist_text = (_("Artist: ") + audio_track.artist) if audio_track.artist else ""
            composer_text = (_("Composer: ") + audio_track.composer) if audio_track.composer else ""
            year_text = (_("Year: ") + str(audio_track.year)) if audio_track.year else ""
        self.label_title_text.setText(title_text)
        self.label_album_text.setText(album_text)
        self.label_artist_text.setText(artist_text)
        self.label_composer_text.setText(composer_text)
        self.label_year_text.setText(year_text)
        self.update_playback_info()
        from muse.ui.playlist_window import MasterPlaylistWindow
        if MasterPlaylistWindow.top_level is not None:
            MasterPlaylistWindow.top_level.on_track_change(audio_track)
        QApplication.processEvents()

    def update_next_up_text(self, next_up_text, no_title=False):
        self._sig_next_up.emit(
            "" if next_up_text is None else str(next_up_text),
            no_title,
        )

    def _do_update_next_up_text(self, next_up_text, no_title):
        if next_up_text is None or (isinstance(next_up_text, str) and next_up_text.strip() == ""):
            next_up_text = ""
        elif not no_title and isinstance(next_up_text, str):
            next_up_text = _("Next Up: ") + next_up_text
        self.label_next_up.setText(str(next_up_text)[:500])
        QApplication.processEvents()

    def update_previous_track_text(self, previous_track_text):
        self._sig_prior_track.emit(
            "" if previous_track_text is None else str(previous_track_text),
        )

    def _do_update_previous_track_text(self, previous_track_text):
        if previous_track_text is None or (isinstance(previous_track_text, str) and previous_track_text.strip() == ""):
            previous_track_text = ""
        else:
            previous_track_text = _("Previous Track: ") + str(previous_track_text)
        self.label_previous_title.setText(str(previous_track_text)[:500])
        self._refresh_session_buttons()
        QApplication.processEvents()

    def update_upcoming_group_text(self, upcoming_group_text, grouping_type=None):
        self._sig_upcoming_group.emit(upcoming_group_text, grouping_type)

    def _do_update_upcoming_group_text(self, upcoming_group_text, grouping_type):
        if upcoming_group_text is None or (isinstance(upcoming_group_text, str) and upcoming_group_text.strip() == ""):
            upcoming_group_text = ""
        else:
            if grouping_type is not None and hasattr(grouping_type, "get_grouping_readable_name"):
                name = grouping_type.get_grouping_readable_name()
                upcoming_group_text = _("Upcoming {0}: {1}").format(name or "Group", upcoming_group_text)
            else:
                upcoming_group_text = _("Upcoming Group: {0}").format(upcoming_group_text)
        self.label_upcoming_group.setText(str(upcoming_group_text)[:500])
        QApplication.processEvents()

    def update_current_group_text(self, group_name, position, total, grouping_type=None):
        self._sig_current_group.emit(group_name, position, total, grouping_type)

    def _do_update_current_group_text(self, group_name, position, total, grouping_type):
        if group_name is None or position is None or total is None:
            self.label_current_group.setText("")
        else:
            type_name = None
            if grouping_type is not None and hasattr(grouping_type, "get_grouping_readable_name"):
                type_name = grouping_type.get_grouping_readable_name()
            prefix = type_name or _("Group")
            # Album, artist and composer names are already shown in the track detail
            # labels, so only show the position counter for those sort types.
            _detail_label_types = {
                PlaylistSortType.ALBUM_SHUFFLE,
                PlaylistSortType.ARTIST_SHUFFLE,
                PlaylistSortType.COMPOSER_SHUFFLE,
            }
            if grouping_type in _detail_label_types:
                text = _("{0}: {1}/{2}").format(prefix, position, total)
            else:
                text = _("{0}: {1} ({2}/{3})").format(prefix, group_name, position, total)
            self.label_current_group.setText(str(text)[:500])
        QApplication.processEvents()

    def update_spot_profile_topics_text(self, muse_text):
        self._sig_spot_profile.emit(str(muse_text) if muse_text is not None else "")

    def _do_update_spot_profile_topics_text(self, muse_text):
        self.label_muse.setText(str(muse_text)[:500])
        QApplication.processEvents()

    def update_label_extension_status(self, extension):
        self._sig_extension_status.emit(str(extension) if extension is not None else "")

    def _do_update_label_extension_status(self, extension):
        self.label_extension_status.setText(str(extension)[:500])
        QApplication.processEvents()

    def update_playback_info(self, directories=None):
        """Update the playback info label with context-aware status.

        Shows the active config's source description when available (e.g.
        search query, directory names, track count), falling back to a plain
        directory count for ALL_MUSIC mode.
        """
        self._update_sort_type_display()
        active = PlaybackStateManager.get_active_config()
        if not active:
            active = PlaybackStateManager.get_master_config()
        if active and hasattr(active, 'playback_configs') and active.playback_configs:
            descs = []
            for pc in active.playback_configs:
                pd = getattr(pc, 'playlist_descriptor', None)
                if pd:
                    descs.append(f"{pd.name}: {pd.get_source_description()}")
                else:
                    count = len(pc.directories) if pc.directories else 0
                    descs.append(_("Directories: {0}").format(count))
            self.label_playback_info.setText(" | ".join(descs))
        else:
            count = len(directories) if isinstance(directories, list) else 0
            self.label_playback_info.setText(_("Directories: {0}").format(count))
        QApplication.processEvents()

    def update_dj_persona_callback(self, persona_name):
        self._sig_dj_persona.emit(str(persona_name) if persona_name is not None else "")

    def _do_update_dj_persona_callback(self, persona_name):
        if persona_name is None or (isinstance(persona_name, str) and persona_name.strip() == ""):
            persona_name = ""
        else:
            persona_name = _("DJ: ") + str(persona_name)
        self.label_dj_persona.setText(str(persona_name)[:100])
        QApplication.processEvents()

    def update_album_artwork(self, image_filepath=None):
        self._sig_album_artwork.emit(image_filepath or "")

    def _do_update_album_artwork(self, image_filepath):
        self._cached_media_frame_handle = self.media_frame.get_media_frame_handle() if hasattr(self.media_frame, "get_media_frame_handle") else None
        if SpinningRecordVideos.is_spinning_record_video(image_filepath):
            # Play it directly rather than through show_image(), which routes videos
            # by the show_videos_in_main_window setting -- that governs video files
            # from the library, not artwork standing in for a missing album image.
            try:
                if self.media_frame.show_video(image_filepath, loop=True):
                    return
            except Exception as e:
                logger.warning(_("Could not play spinning record video {0}: {1}").format(image_filepath, e))
            image_filepath = SpinningRecordVideos.source_image_for(image_filepath)
        self.media_frame.show_image(image_filepath if image_filepath else None)

    def set_album_artwork_video_paused(self, paused=True):
        self._sig_artwork_video_paused.emit(bool(paused))

    def _do_set_album_artwork_video_paused(self, paused):
        try:
            self.media_frame.set_video_paused(paused)
        except Exception as e:
            logger.warning(_("Could not {0} the artwork video: {1}").format('pause' if paused else 'resume', e))

    def _cache_media_frame_handle(self):
        """Update cached window handle for VLC (must run on main thread)."""
        if hasattr(self, "media_frame") and hasattr(self.media_frame, "get_media_frame_handle"):
            self._cached_media_frame_handle = self.media_frame.get_media_frame_handle()

    def _maybe_prompt_vlc_cache_fix(self) -> None:
        """Windows: offer to run the elevated VLC plugin cache fixer when the cache is stale."""
        from lib import vlc_plugin_cache as vpc

        if not vpc.should_show_windows_stale_cache_dialog(config.auto_fix_vlc_plugin_cache):
            return
        vpc.mark_windows_stale_cache_dialog_shown()
        title = _("VLC plugin cache")
        body = _(
            "The VLC plugin index is out of date (often after a VLC update). "
            "Updating it requires administrator permission.\n\n"
            "Start the repair tool in a separate window? It will prompt for permission there."
        )
        reply = QMessageBox.question(
            self,
            title,
            body,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply == QMessageBox.StandardButton.Yes:
            vpc.launch_windows_vlc_cache_fixer()

    def _setup_media_keys(self):
        """Set up media key bindings for keyboard media control buttons."""
        self._media_key_handler = MediaKeyHandler(
            previous_callback=self.previous,
            next_callback=self.next,
            play_pause_callback=self._toggle_play_pause,
        )
        self._media_key_handler.setup_qt(self)

    def _bind(self, key_sequence: str, callback, guarded: bool = True) -> None:
        """Bind a keyboard shortcut to *callback* on this window."""
        shortcut = QShortcut(QKeySequence(key_sequence), self)
        shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        if guarded:
            def _guarded_callback():
                if not self.isActiveWindow():
                    return
                callback()

            shortcut.activated.connect(_guarded_callback)
        else:
            shortcut.activated.connect(callback)
        if not hasattr(self, "_shortcuts"):
            self._shortcuts = []
        self._shortcuts.append(shortcut)

    def _setup_shortcuts(self):
        """Set up local keyboard shortcuts for the main window."""
        self._bind("Space", self._toggle_play_pause)
        self._bind("Ctrl+D", self.toggle_debug, guarded=False)
        self._bind("F11", self.toggle_fullscreen)
        self._bind("Escape", self._exit_fullscreen_via_escape, guarded=False)

    def _toggle_play_pause(self):
        """Toggle playback state between running and paused."""
        if self.current_run and self.current_run.is_started and not self.current_run.is_complete:
            self.pause()
        else:
            self.run()

    def _set_playback_paused_ui(self, paused: bool):
        self._is_playback_paused = bool(paused)
        self.media_frame.set_playback_paused(self._is_playback_paused)
        self._refresh_transport_controls_ui()

    def _refresh_transport_controls_ui(self):
        """Sync transport button labels/visibility with active run state."""
        if hasattr(self, "_controls_layout"):
            if self._run_controls_active:
                self._controls_layout.addWidget(self.run_btn, 0, 0, 1, 1)
            else:
                self._controls_layout.addWidget(self.run_btn, 0, 0, 1, 2)
        if self._run_controls_active:
            self.next_btn.show()
            self.next_grouping_btn.show()
            self.cancel_btn.show()
            self.shutdown_after_track_btn.show()
            if self._is_playback_paused:
                self.run_btn.setText(_("Continue"))
            else:
                self.run_btn.setText(_("Pause"))
            self.run_btn.setStyleSheet(
                "QPushButton { background-color: #315d8f; font-weight: 600; }"
                "QPushButton:hover { background-color: #3a6da7; }"
            )
        else:
            self.next_btn.hide()
            self.next_grouping_btn.hide()
            self.cancel_btn.hide()
            self.shutdown_after_track_btn.hide()
            self.run_btn.setText(_("Play"))
            self.run_btn.setStyleSheet(
                "QPushButton { background-color: #2b4f7a; font-weight: 600; }"
                "QPushButton:hover { background-color: #34608f; }"
            )

    def keyPressEvent(self, event: QKeyEvent):
        """Handle key press events, including media keys."""
        # Try to handle media keys first (fallback when pynput is not available)
        # If pynput is installed, media keys are handled globally via setup_qt()
        if self._media_key_handler is not None:
            if self._media_key_handler.handle_qt_key_event(event.nativeVirtualKey()):
                event.accept()
                return
        
        # Call parent implementation for other keys
        super().keyPressEvent(event)

    def get_media_frame_handle(self):
        # Return handle cached on main thread; worker threads must not call widget methods
        if self._cached_media_frame_handle is not None:
            return self._cached_media_frame_handle
        return self.media_frame.get_media_frame_handle() if hasattr(self.media_frame, "get_media_frame_handle") else None

    def update_playlist_state(self, strategy=None, staged_playlist=None):
        if strategy is not None:
            self.playlist_strategy_combo.setCurrentText(strategy.get_translation())
            self.runner_app_config.playback_master_strategy = strategy.value
        if staged_playlist is not None and not self.current_run.is_started:
            self.update_next_up_text(_("Staged Playlist: ") + str(staged_playlist))
        elif staged_playlist is None and not self.current_run.is_started:
            self.update_next_up_text("")

    def update_favorite_status(self, track):
        self._sig_favorite_status.emit(track)

    def _do_update_favorite_status(self, track):
        from muse.ui.favorites_window import FavoritesWindow
        is_favorited = FavoritesWindow.is_track_favorited(track)
        if self.favorite_check.isChecked() != is_favorited:
            self.favorite_check.setChecked(is_favorited)

    def get_current_track(self):
        if self.current_run and not self.current_run.is_complete:
            try:
                return (
                    self.current_run.get_current_track()
                    if self.current_run.is_started else None
                )
            except (RuntimeError, AttributeError):
                return None
        return None

    def _find_track(self, search_query):
        from muse.ui.search_window import SearchWindow
        return SearchWindow.find_track(self.library_data, search_query)

    def search_and_play(self, search_query):
        track = self._find_track(search_query)
        if track:
            playlist_sort_type = getattr(search_query, "get_playlist_sort_type", lambda: None)()
            self.start_playback(track=track, playlist_sort_type=playlist_sort_type,
                                use_all_music=True)
        else:
            self.alert(_("Error"), _("Track not found in library for query: ") + "\n\n" + str(search_query), kind="error")

    def add_favorite(self, favorite):
        try:
            from muse.ui.favorites_window import FavoritesWindow
            return FavoritesWindow.add_favorite(favorite, is_new=True, app_actions=self.app_actions, from_favorite_window=False)
        except Exception as e:
            self.alert(_("Error"), str(e), kind="error")
            return False

    @property
    def library_data(self):
        if self._library_data is None:
            self._library_data = LibraryData()
        return self._library_data

    def open_text(self):
        if self.current_run is None or self.current_run.is_complete or self.current_run.is_cancelled():
            return
        self.current_run.open_text()

    def toggle_fullscreen(self):
        self.fullscreen = not self.fullscreen
        title_bar = self.get_title_bar()
        if self.fullscreen:
            self.sidebar.setVisible(False)
            if title_bar:
                title_bar.setVisible(False)
            self.showFullScreen()
        else:
            self.sidebar.setVisible(True)
            if title_bar:
                title_bar.setVisible(True)
            self.showNormal()

    def _exit_fullscreen_via_escape(self):
        if self.fullscreen:
            self.toggle_fullscreen()

    def toggle_theme(self):
        AppStyle.IS_DEFAULT_THEME = not AppStyle.IS_DEFAULT_THEME
        is_dark = AppStyle.IS_DEFAULT_THEME
        # Update main stylesheet
        stylesheet = AppStyle.get_stylesheet() + AppStyle.get_frameless_stylesheet(is_dark)
        self.setStyleSheet(stylesheet)
        self.media_frame.set_background_color(AppStyle.MEDIA_BG if is_dark else AppStyle.LIGHT_MEDIA_BG)
        # Apply theme to custom title bar
        self.apply_frameless_theme(is_dark)
        self.toast(_("Theme switched to {0}.").format(AppStyle.get_theme_name()))

    def toggle_debug(self) -> None:
        config.debug = not config.debug
        set_logger_level(config.debug)
        suffix = " (Debug)" if config.debug else ""
        self.setWindowTitle(_(" Muse ") + suffix)
        self.toast(
            _("Debug mode toggled.")
            + (" (Enabled)" if config.debug else " (Disabled)")
        )

    def toast(self, message):
        logger.info("Toast: %s", message)
        self._sig_toast.emit(message)

    def _do_show_radio_suggestion(self, suggestion):
        from muse.ui.radio_suggestion_window import RadioSuggestionWindow
        RadioSuggestionWindow.show_suggestion(self, self.app_actions, suggestion)

    def _do_radio_title_changed(self, station_uuid):
        from muse.ui.radio_suggestion_window import RadioSuggestionWindow
        RadioSuggestionWindow.station_title_changed(station_uuid)

    def _do_toast(self, message):
        msg = QMessageBox(self)
        msg.setWindowTitle("")
        msg.setText(message)
        msg.setStandardButtons(QMessageBox.StandardButton.Ok)
        msg.setModal(False)
        msg.show()
        QTimer.singleShot(2000, msg.close)

    def construct_preset(self, name):
        args, _ = self.get_args()
        self.runner_app_config.set_from_run_config(args)
        from muse.ui.preset import Preset
        return Preset.from_runner_app_config(name, self.runner_app_config)

    def start_run_from_preset(self, preset, manual=True):
        if getattr(preset, "playlist_sort_types", None) and len(preset.playlist_sort_types) > 0:
            self.sort_type_combo.setCurrentText(preset.playlist_sort_types[0].get_translation())
        elif getattr(preset, "playlist_sort_type", None):
            sort_val = preset.playlist_sort_type
            if hasattr(sort_val, "get_translation"):
                sort_val = sort_val.get_translation()
            self.sort_type_combo.setCurrentText(sort_val)
        QApplication.processEvents()

    @require_password(ProtectedActions.VIEW_LIBRARY)
    def open_library_window(self):
        from muse.ui.library_window import LibraryWindow
        LibraryWindow(self, self.app_actions, self.library_data)

    @require_password(ProtectedActions.EDIT_LIBRARY_VOCABULARY)
    def open_composers_window(self):
        from muse.ui.composers_window import ComposersWindow
        ComposersWindow(self, self.app_actions)

    @require_password(ProtectedActions.EDIT_LIBRARY_VOCABULARY)
    def open_forms_window(self):
        from muse.ui.forms_window import FormsWindow
        FormsWindow(self, self.app_actions)

    @require_password(ProtectedActions.EDIT_LIBRARY_VOCABULARY)
    def open_genres_window(self):
        from muse.ui.genres_window import GenresWindow
        GenresWindow(self, self.app_actions)

    @require_password(ProtectedActions.EDIT_LIBRARY_VOCABULARY)
    def open_artists_window(self):
        from muse.ui.artists_window import ArtistsWindow
        ArtistsWindow(self, self.app_actions)

    @require_password(ProtectedActions.EDIT_LIBRARY_VOCABULARY)
    def open_instruments_window(self):
        from muse.ui.instruments_window import InstrumentsWindow
        InstrumentsWindow(self, self.app_actions)

    @require_password(ProtectedActions.EDIT_PERSONAS)
    def open_personas_window(self):
        from muse.ui.personas_window import PersonasWindow
        PersonasWindow(self, self.app_actions)

    @require_password(ProtectedActions.EDIT_SCHEDULES)
    def open_schedules_window(self):
        from muse.ui.schedules_window import SchedulesWindow
        SchedulesWindow(self, self.app_actions)

    @require_password(ProtectedActions.RUN_SEARCH)
    def open_search_window(self):
        from muse.ui.search_window import SearchWindow
        SearchWindow(self, self.app_actions, self.library_data)

    def open_track_details_window(self, track):
        try:
            from muse.ui.track_details_window import TrackDetailsWindow
            TrackDetailsWindow(self, self.app_actions, track)
        except Exception as e:
            self.alert(_("Error"), str(e), kind="error")

    @require_password(ProtectedActions.EDIT_EXTENSIONS)
    def open_extensions_window(self):
        from muse.ui.extensions_window import ExtensionsWindow
        ExtensionsWindow(self, self.app_actions, self.library_data)

    @require_password(ProtectedActions.EDIT_BLACKLIST)
    def open_blacklist_window(self):
        from muse.ui.blacklist_window import BlacklistWindow
        BlacklistWindow(self, self.app_actions)

    @require_password(ProtectedActions.EDIT_PLAYLISTS)
    def open_playlist_window(self):
        from muse.ui.playlist_window import MasterPlaylistWindow
        MasterPlaylistWindow(self, self.app_actions, self.library_data)

    @require_password(ProtectedActions.EDIT_FAVORITES)
    def open_favorites_window(self):
        from muse.ui.favorites_window import FavoritesWindow
        FavoritesWindow(self, self.app_actions, self.library_data)

    @require_password(ProtectedActions.VIEW_HISTORY)
    def open_history_window(self):
        from muse.ui.history_window import HistoryWindow
        HistoryWindow(self, self.app_actions, self.library_data)

    def open_weather_window(self):
        from muse.ui.weather_window import WeatherWindow
        WeatherWindow(self, self.app_actions)

    def open_lastfm_window(self):
        from muse.ui.lastfm_window import LastFmLibraryWindow
        LastFmLibraryWindow(self, self.app_actions)

    def open_network_media_window(self):
        from muse.ui.network_media_window import NetworkMediaWindow
        if NetworkMediaWindow.top_level is not None:
            NetworkMediaWindow.top_level.raise_()
            NetworkMediaWindow.top_level.activateWindow()
            return
        NetworkMediaWindow(self, self.app_actions)

    def open_tts_window(self):
        from muse.ui.tts_window import TTSWindow
        TTSWindow(self, self.app_actions)

    def open_timer_window(self):
        from muse.ui.timer_window import TimerWindow
        TimerWindow(self, self.app_actions)

    @require_password(ProtectedActions.EDIT_CONFIGURATION)
    def open_audio_device_window(self):
        try:
            from muse.ui.audio_device_window import AudioDeviceWindow
            AudioDeviceWindow(self, self.app_actions)
        except Exception as e:
            self.alert(_("Error"), str(e), kind="error")

    @require_password(ProtectedActions.EDIT_CONFIGURATION)
    def open_configuration_window(self):
        from muse.ui.configuration_window import ConfigurationWindow
        ConfigurationWindow(self, self.app_actions)

    @require_password(ProtectedActions.ACCESS_ADMIN)
    def open_password_admin_window(self):
        try:
            from muse.ui.auth.password_admin_window import PasswordAdminWindow
            PasswordAdminWindow(self, self.app_actions)
        except Exception as e:
            self.handle_error(str(e), title=_("Password Admin Window Error"))


_QT_MSG_LOG_LEVELS = {
    QtMsgType.QtDebugMsg: logging.DEBUG,
    QtMsgType.QtInfoMsg: logging.INFO,
    QtMsgType.QtWarningMsg: logging.WARNING,
    QtMsgType.QtCriticalMsg: logging.ERROR,
    QtMsgType.QtFatalMsg: logging.CRITICAL,
}


def _log_qt_message(msg_type, context, message):
    logger.log(_QT_MSG_LOG_LEVELS.get(msg_type, logging.WARNING), "Qt: %s", message)


def _route_qt_messages_to_logger():
    """Send Qt's own warnings and errors through the app logger.

    Qt's default handler writes byte strings to the C-level stderr. A Nuitka
    build with --windows-console-mode=attach puts that stream in wide-character
    (_O_U8TEXT) mode, and the C runtime aborts the process (0xc0000409 in
    ucrtbase.dll) on a byte write to it, so any Qt warning would kill the app.
    """
    qInstallMessageHandler(_log_qt_message)


def _report_source_drift(window):
    """In a build, log whether the source checkout it was built from has
    changed since, and tell the user with a toast when it has."""
    try:
        result = source_drift()
    except Exception as e:
        logger.error(_("Could not compare this build with its source checkout: {0}").format(e))
        return
    if result:
        drifted, message = result
        if drifted:
            logger.warning(message)
            window.toast(_("This build no longer matches its source code. See the log for details."))
        else:
            logger.info(message)


def _smoke_test(expect_oqs: bool = False) -> int:
    """Check that a build can start, without opening a window. Returns an exit code."""
    from PySide6.QtGui import QImageReader
    from muse.utils.smoke_test import SmokeTest

    smoke = SmokeTest()
    smoke.run_all(expect_oqs=expect_oqs)

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _route_qt_messages_to_logger()
    qt_app = QApplication([])
    reader = QImageReader(resource_path("assets", "icon.png"))
    can_read = reader.canRead()
    smoke.check("app icon (PNG image plugin)", can_read, "" if can_read else reader.errorString())
    qt_app.quit()
    return smoke.result()


def main():
    if "--smoke-test" in sys.argv[1:]:
        try:
            exit_code = _smoke_test(expect_oqs="--expect-oqs" in sys.argv[1:])
        except Exception:
            # An error in a check must fail the smoke test, not end it with status 0.
            traceback.print_exc()
            exit_code = 1
        sys.exit(exit_code)
    logger.info(describe_version())
    try:
        enable_fault_log()
    except Exception as e:
        logger.error(_("Could not open the fault log: {0}").format(e))
    _route_qt_messages_to_logger()
    app = QApplication(sys.argv)
    app.setApplicationName("Muse")
    # Set application-level icon (used for taskbar, Alt+Tab, etc.)
    # Note: The title bar icon is set separately in MuseAppQt.__init__
    icon_path = resource_path("assets", "icon.png")
    if os.path.isfile(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    window = MuseAppQt()
    # Set default size before restoring geometry (in case no saved geometry exists)
    window.resize(1200, 700)
    # Restore saved window geometry (handled by SmartMainWindow)
    window.restore_window_geometry()
    window.show()
    if not FFmpegHandler.ffmpeg_available:
        QTimer.singleShot(0, lambda: window.alert(
            _("FFmpeg not found"),
            _("Muse needs FFmpeg to play tracks, but ffmpeg was not found on PATH. "
              "Install FFmpeg, then restart Muse. See the README for details."),
            kind="warning",
        ))
    threading.Thread(target=remove_stale_unpack_dirs, name="unpack-cleanup", daemon=True).start()
    # Runs git, which can take a moment.
    threading.Thread(target=_report_source_drift, args=(window,), name="source-drift", daemon=True).start()

    def graceful_shutdown(*args):
        logger.info(_("Caught signal, shutting down gracefully..."))
        window.close()  # Triggers closeEvent which handles everything

    try:
        signal.signal(signal.SIGINT, graceful_shutdown)
        signal.signal(signal.SIGTERM, graceful_shutdown)
    except (ValueError, AttributeError):
        pass

    sys.exit(app.exec())


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()
