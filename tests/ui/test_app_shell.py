"""Smoke tests for the main Qt application window."""

import os

import pytest

from tests.utils.qt_test_helpers import process_events_for, read_preview_items


@pytest.mark.ui
class TestAppShell:
    def test_get_current_track_safe_before_run_initializes(
        self,
        qapp,
        fixture_library_data,
        audio_library_media_tracks,
        monkeypatch,
    ):
        """``get_current_track`` must not raise before the Run's Playback is initialized.

        Sequence that triggered the regression: ``_run_impl`` calls
        ``_show_progress_widgets`` (→ ``_refresh_session_buttons`` →
        ``get_current_track``) synchronously on the main thread *before*
        ``Utils.start_thread`` hands off to the VLC worker.  At that moment
        ``current_run`` is still the placeholder Run (``_playback=None``,
        ``is_started=False``).

        We block only the background thread from starting so the test stays
        deterministic; everything up to that hand-off runs for real.
        """
        from muse.ui.main_window import MainWindow
        from lib.utils import Utils

        monkeypatch.setattr(Utils, "start_thread", staticmethod(lambda *a, **kw: None))

        window = MainWindow()
        window.show()
        process_events_for(0.2)

        # Sanity: placeholder Run, no Playback assigned yet.
        assert not window.current_run.is_started
        assert window.current_run._playback is None

        # Press play with a real fixture track.
        window.start_playback(track=audio_library_media_tracks[0])

        # Let the debouncer fire _run_impl on the main thread (debounce = 0.4 s).
        process_events_for(0.6)

        # _run_impl called _show_progress_widgets → _refresh_session_buttons →
        # get_current_track while current_run was still the uninitialised
        # placeholder.  Both assertions below would have failed before the fix.
        assert window._run_controls_active, "_show_progress_widgets was not called"
        assert window.get_current_track() is None

        window.close()
        process_events_for(0.5)
        qapp.processEvents()

    def test_start_playback_search_query_reaches_run_config(
        self, qapp, fixture_library_data, audio_library_media_tracks, monkeypatch,
    ):
        """search_query has to survive four hops (start_playback -> run ->
        the debouncer -> _run_impl -> get_args) before it lands on the
        RunConfig that PlaybackConfig actually reads."""
        from muse.ui.main_window import MainWindow
        from lib.utils import Utils

        captured = {}
        monkeypatch.setattr(
            Utils, "start_thread",
            staticmethod(lambda fn, use_asyncio=False, args=None: captured.setdefault("args", args[0])),
        )

        window = MainWindow()
        window.show()
        process_events_for(0.2)

        window.start_playback(track=audio_library_media_tracks[0],
                              search_query={"composer": "Mozart"})
        process_events_for(0.6)

        assert captured["args"].search_query == {"composer": "Mozart"}

        window.close()
        process_events_for(0.5)
        qapp.processEvents()

    def test_start_playback_from_a_worker_thread_runs_on_the_ui_thread(
        self, qapp, fixture_library_data, audio_library_media_tracks, monkeypatch,
    ):
        """The radio watch-list calls start_play_callback from its poll threads;
        the call has to be re-delivered on the UI thread and still arrive."""
        import threading

        from muse.ui.main_window import MainWindow
        from lib.utils import Utils

        captured = {}
        monkeypatch.setattr(
            Utils, "start_thread",
            staticmethod(lambda fn, use_asyncio=False, args=None: captured.setdefault("args", args[0])),
        )

        window = MainWindow()
        window.show()
        process_events_for(0.2)

        seen_threads = []
        original_run = window.run

        def recording_run(*a, **kw):
            seen_threads.append(threading.current_thread() is threading.main_thread())
            return original_run(*a, **kw)

        monkeypatch.setattr(window, "run", recording_run)
        worker = threading.Thread(target=lambda: window.start_playback(
            track=audio_library_media_tracks[0], search_query={"composer": "Mozart"}))
        worker.start()
        worker.join(2.0)
        process_events_for(0.8)

        assert seen_threads == [True]
        assert captured["args"].search_query == {"composer": "Mozart"}

        window.close()
        process_events_for(0.5)
        qapp.processEvents()

    def test_playlist_has_all_library_tracks_after_play(
        self,
        qapp,
        fixture_library_data,
        audio_library_media_tracks,
        monkeypatch,
    ):
        """After pressing Play the playlist window must show every library track.

        Regression: an inverted is_stream() condition in PlaybackConfig.get_list()
        caused local-media runs to build a single-track playlist.

        VLC's INSTANCE and Playback.run are the only stubs — no audio hardware
        needed and the VLC wait-loop doesn't block.  Everything else (buttons,
        combo, window opening, playlist rendering) drives itself.
        """
        import time as _time
        from unittest.mock import MagicMock
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        import muse.core.playback as playback_mod
        from muse.ui.main_window import MainWindow
        from muse.core.playback import Playback
        from muse.ui.playlist_window import MasterPlaylistWindow
        from muse.utils.globals import PlaybackMasterStrategy

        mock_vlc_inst = MagicMock()
        mock_vlc_inst.media_player_new.return_value = MagicMock()
        monkeypatch.setattr(playback_mod, "INSTANCE", mock_vlc_inst)
        monkeypatch.setattr(Playback, "run", lambda self: None)

        window = MainWindow()
        window.show()
        process_events_for(0.2)

        # Configure via the UI combo, then click Play.
        window.playlist_strategy_combo.setCurrentText(
            PlaybackMasterStrategy.ALL_MUSIC.get_translation()
        )
        QTest.mouseClick(window.run_btn, Qt.MouseButton.LeftButton)

        # Wait for the background thread to create the Run and complete
        # (Playback.run is a no-op so it finishes almost immediately).
        expected_count = len(audio_library_media_tracks)
        deadline = _time.time() + 5.0
        while _time.time() < deadline:
            process_events_for(0.2)
            run = window.current_run
            if run is not None and not run.is_placeholder() and run.is_complete:
                break

        run = window.current_run
        assert run is not None and not run.is_placeholder(), "Run never started"
        assert run.is_complete, "Run did not complete within timeout"

        # Core assertion: every library track must be in the playlist.
        pc = run._playback._playback_config.playback_configs[0]
        assert pc.get_list().size() == expected_count, (
            f"PlaybackConfig.get_list() returned {pc.get_list().size()} track(s); "
            f"expected {expected_count}. Likely cause: inverted is_stream() condition."
        )

        # Click the Playlists button — the real window opens via window.app_actions.
        QTest.mouseClick(window.playlists_btn, Qt.MouseButton.LeftButton)
        process_events_for(0.3)

        playlist_win = MasterPlaylistWindow.top_level
        assert playlist_win is not None, "Playlist window did not open"

        # PlaybackStateManager is cleared on run completion, so feed the master
        # directly — the same pattern used in the dedicated playlist window tests.
        master = run._playback._playback_config
        master.next_track()  # establish queue position so pending_tracks is non-empty
        playlist_win._update_live_preview(master)
        process_events_for(0.2)

        items = read_preview_items(playlist_win)
        assert len(items) > 0, "Playlist preview is empty"

        # Validate titles: every row shown must be a real fixture track, and
        # the first page of the sorted playlist must all appear in the preview.
        library_keys = {
            MasterPlaylistWindow._format_track(t) for t in audio_library_media_tracks
        }
        displayed_keys = [
            text.split(". ", 1)[1] for text, _ in items if ". " in text
        ]
        for key in displayed_keys:
            assert key in library_keys, (
                f"Playlist window shows unexpected track: '{key}'"
            )

        # The preview shows: current track (highlighted at row 0) + first 29 pending
        # tracks — i.e. sorted_tracks[:30] in total.
        playlist = pc.get_list()
        preview_keys = set(displayed_keys)
        for track in playlist.sorted_tracks[:30]:
            expected_key = MasterPlaylistWindow._format_track(track)
            assert expected_key in preview_keys, (
                f"Expected track '{expected_key}' missing from playlist window preview."
            )

        playlist_win.close()
        window.close()
        process_events_for(0.5)
        qapp.processEvents()

    def test_toggle_fullscreen_hides_sidebar_and_title_bar(self, qapp, isolated_singletons):
        """Fullscreen must hide the sidebar and title bar, not just resize the
        window, otherwise the media frame isn't actually the only thing shown.

        Escape must also exit fullscreen: it's the only way back once the
        title bar (where the "Toggle Fullscreen" menu item lives) is hidden.
        """
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        from muse.ui.main_window import MainWindow

        window = MainWindow()
        window.show()
        window.activateWindow()
        process_events_for(0.3)

        assert not window.fullscreen
        assert window.sidebar.isVisible()
        assert window.get_title_bar().isVisible()
        assert not window.isFullScreen()

        window.toggle_fullscreen()
        process_events_for(0.2)

        assert window.fullscreen
        assert not window.sidebar.isVisible()
        assert not window.get_title_bar().isVisible()
        assert window.isFullScreen()

        # Escape while not in fullscreen must be a no-op (window stays open).
        window.toggle_fullscreen()  # back to normal
        process_events_for(0.2)
        QTest.keyClick(window, Qt.Key.Key_Escape)
        process_events_for(0.2)
        assert not window.fullscreen
        assert window.isVisible()

        # Escape while in fullscreen must exit it via the real key binding.
        window.toggle_fullscreen()
        process_events_for(0.2)
        assert window.fullscreen
        QTest.keyClick(window, Qt.Key.Key_Escape)
        process_events_for(0.2)

        assert not window.fullscreen
        assert window.sidebar.isVisible()
        assert window.get_title_bar().isVisible()
        assert not window.isFullScreen()

        window.close()
        process_events_for(0.5)
        qapp.processEvents()

    def test_main_window_constructs_and_closes(self, qapp, isolated_singletons):
        """Boot ``MainWindow`` offscreen with isolated caches; no playback started."""
        from muse.ui.main_window import MainWindow

        window = MainWindow()
        window.resize(800, 600)
        window.show()
        process_events_for(1.0)
        assert window.isVisible()

        cache_dir = os.environ.get("MUSE_CACHE_DIR", "")
        assert cache_dir
        assert cache_dir in str(
            __import__("muse.utils.app_info_cache", fromlist=["app_info_cache"]).app_info_cache._cache_loc
        )

        window.close()
        process_events_for(0.5)
        qapp.processEvents()

    def test_continue_session_keeps_all_music_and_radio_still_starts(
        self, qapp, fixture_library_data, audio_library_media_tracks, monkeypatch,
    ):
        """Continue after a library search must not leave Playlist Config selected.

        The saved session is replayed for that one run. The control stays on
        All Music, so a later stream (which does not pass use_all_music) still
        starts. A Playlist Config left over with no master playlist falls back
        to All Music instead of raising.
        """
        from muse.ui.main_window import MainWindow
        from muse.core.playback_session import PlaybackSession, PlaybackSessionStore
        from muse.core.playback_state import PlaybackStateManager
        from muse.utils.globals import PlaybackMasterStrategy
        from lib.utils import Utils

        track = audio_library_media_tracks[0]
        PlaybackSessionStore.save(PlaybackSession(
            resolved_tracks=[track.filepath],
            current_track_filepath=track.filepath,
            position_ms=1000,
        ))
        PlaybackStateManager.clear_master_config()

        captured = []

        def capture_start(fn, use_asyncio=False, args=None):
            captured.append(args[0])

        monkeypatch.setattr(Utils, "start_thread", staticmethod(capture_start))

        window = MainWindow()
        window.show()
        process_events_for(0.2)
        all_music = PlaybackMasterStrategy.ALL_MUSIC.get_translation()
        window.playlist_strategy_combo.setCurrentText(all_music)

        window.continue_last_session()
        process_events_for(0.6)

        assert window.playlist_strategy_combo.currentText() == all_music
        assert PlaybackMasterStrategy.get(
            window.runner_app_config.playback_master_strategy
        ) == PlaybackMasterStrategy.ALL_MUSIC
        assert captured[-1].playback_master_strategy == PlaybackMasterStrategy.PLAYLIST_CONFIG

        window.job_queue.job_running = False
        PlaybackStateManager.clear_master_config()
        window.playlist_strategy_combo.blockSignals(True)
        window.playlist_strategy_combo.setCurrentText(
            PlaybackMasterStrategy.PLAYLIST_CONFIG.get_translation()
        )
        window.playlist_strategy_combo.blockSignals(False)
        window.runner_app_config.playback_master_strategy = PlaybackMasterStrategy.PLAYLIST_CONFIG.value

        window.start_playback(track=track)
        process_events_for(0.6)

        assert window.playlist_strategy_combo.currentText() == all_music
        assert PlaybackMasterStrategy.get(
            window.runner_app_config.playback_master_strategy
        ) == PlaybackMasterStrategy.ALL_MUSIC
        assert captured[-1].playback_master_strategy == PlaybackMasterStrategy.ALL_MUSIC

        window.close()
        process_events_for(0.5)
        qapp.processEvents()
