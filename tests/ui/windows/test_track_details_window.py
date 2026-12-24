"""Track details window tests."""

import os

import pytest
from PySide6.QtWidgets import QLabel

from tests.utils.qt_test_helpers import process_events_for


@pytest.mark.ui
class TestTrackDetailsWindow:
    def test_displays_fixture_track_metadata(
        self, qapp, qt_master, mock_app_actions, audio_library_media_tracks
    ):
        from muse.ui.track_details_window import TrackDetailsWindow

        track = audio_library_media_tracks[0]
        win = TrackDetailsWindow(qt_master, mock_app_actions, track)
        process_events_for(0.3)

        assert win.isVisible()
        assert win.title_edit.text() == (track.title or "")
        assert win.composer_edit.text() == (track.composer or "")
        assert win.album_edit.text() == (track.album or "")
        assert win.artist_edit.text() == (track.artist or "")

        label_texts = " ".join(w.text() for w in win.findChildren(QLabel))
        assert os.path.basename(track.filepath) in label_texts
        assert track.get_track_length() > 0
        win.close()

    def test_an_unchanged_composer_is_not_written_back(
        self, qapp, qt_master, mock_app_actions, audio_library_media_tracks
    ):
        """The field shows the resolved composer name, which can differ from the file's
        tag; saving another field must not overwrite the tag with it."""
        from muse.ui.track_details_window import TrackDetailsWindow

        win = TrackDetailsWindow(qt_master, mock_app_actions, audio_library_media_tracks[0])
        process_events_for(0.3)
        win.title_edit.setText("Zz Changed Title")
        metadata, errors = win._collect_metadata()
        assert not errors
        assert "composer" not in metadata
        win.composer_edit.setText("Zz Edited Composer")
        assert win._collect_metadata()[0]["composer"] == "Zz Edited Composer"
        win.close()

    def test_reload_from_file_replaces_cached_values(
        self, qapp, qt_master, mock_app_actions, audio_library_media_tracks, monkeypatch
    ):
        import muse.library_data.library_data as library_data_module
        from muse.library_data.media_track import MediaTrack
        from muse.ui.track_details_window import TrackDetailsWindow

        monkeypatch.setattr(library_data_module, "reset_store", lambda: None)
        track = audio_library_media_tracks[0]
        from_file = MediaTrack(track.filepath).title
        track.title = "Stale Title"
        win = TrackDetailsWindow(qt_master, mock_app_actions, track)
        process_events_for(0.3)
        assert win.title_edit.text() == "Stale Title"

        win.reload_btn.click()

        assert track.title == from_file
        assert win.title_edit.text() == (from_file or "")
        win.close()

    def test_plays_line_shows_the_recorded_count(
        self, qapp, qt_master, mock_app_actions, audio_library_media_tracks
    ):
        import datetime

        from muse.library_data import play_counts
        from muse.ui.track_details_window import TrackDetailsWindow

        track = audio_library_media_tracks[0]
        play_counts.record_play(track, when=datetime.datetime(2026, 9, 28, 10, 0))
        play_counts.record_play(track, when=datetime.datetime(2026, 9, 29, 10, 0))
        win = TrackDetailsWindow(qt_master, mock_app_actions, track)
        process_events_for(0.3)

        from lib.translations import I18N
        assert win._plays_label.text() == I18N._("Plays: {0} (last: {1})").format(2, "2026-09-29")
        win.close()

    def test_plays_line_shows_zero_for_an_unplayed_track(
        self, qapp, qt_master, mock_app_actions, audio_library_media_tracks
    ):
        from muse.ui.track_details_window import TrackDetailsWindow
        from lib.translations import I18N

        win = TrackDetailsWindow(qt_master, mock_app_actions, audio_library_media_tracks[0])
        process_events_for(0.3)
        assert win._plays_label.text() == I18N._("Plays: {0}").format(0)
        win.close()
