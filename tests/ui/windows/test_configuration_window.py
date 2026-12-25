"""
UI tests for ConfigurationWindow — Playlist Options and General tabs.

Covers the exclusion-filter list widget: loading from app_info_cache,
adding entries (button and Return key), duplicate/empty-string guards,
removing selected entries, and saving back to app_info_cache.

Also covers the General tab's Language Learning list widget (loading
from config.muse_language_learning_languages, add/remove, save), and
contains a signal-bridge regression test: verifies that a signal-based
toast implementation delivers the slot call on the main thread even
when toast() is called from a background thread.
"""
import importlib
import threading
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from muse.core.playlist import TRACK_EXCLUSIONS_KEY, DEFAULT_TRACK_EXCLUSIONS
from tests.utils.qt_test_helpers import process_events_for
from lib.translations import I18N

_ = I18N._


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _open_window(qt_master, mock_app_actions):
    from muse.ui.configuration_window import ConfigurationWindow
    win = ConfigurationWindow(qt_master, mock_app_actions)
    process_events_for(0.1)
    return win


def _switch_to_playlist_options(win):
    notebook = win.notebook
    for i in range(notebook.count()):
        if _("Playlist Options") in notebook.tabText(i):
            notebook.setCurrentIndex(i)
            QApplication.processEvents()
            return
    raise AssertionError("Playlist Options tab not found")


def _switch_to_general(win):
    notebook = win.notebook
    for i in range(notebook.count()):
        if _("General") in notebook.tabText(i):
            notebook.setCurrentIndex(i)
            QApplication.processEvents()
            return
    raise AssertionError("General tab not found")


def _close_clean(win):
    """Close the window without triggering the unsaved-changes dialog."""
    import importlib
    cfg_mod = importlib.import_module("muse.utils.config")
    cfg_mod.config.clear_changes()
    win.close()
    QApplication.processEvents()


# ---------------------------------------------------------------------------
# Playlist Options tab — loading
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestPlaylistOptionsTabLoading:
    def test_tab_exists(self, qapp, qt_master, mock_app_actions):
        win = _open_window(qt_master, mock_app_actions)
        labels = [win.notebook.tabText(i) for i in range(win.notebook.count())]
        assert any(_("Playlist Options") in t for t in labels)
        _close_clean(win)

    def test_default_exclusions_loaded_on_open(self, qapp, qt_master, mock_app_actions):
        from muse.utils.app_info_cache import app_info_cache
        app_info_cache.set(TRACK_EXCLUSIONS_KEY, list(DEFAULT_TRACK_EXCLUSIONS))
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)
        items = [win._exclusions_list.item(i).text()
                 for i in range(win._exclusions_list.count())]
        assert items == list(DEFAULT_TRACK_EXCLUSIONS)
        _close_clean(win)

    def test_default_exclusions_shown_when_none_saved(self, qapp, qt_master, mock_app_actions):
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)
        items = [win._exclusions_list.item(i).text()
                 for i in range(win._exclusions_list.count())]
        assert items == list(DEFAULT_TRACK_EXCLUSIONS)
        _close_clean(win)

    def test_custom_exclusions_loaded_on_open(self, qapp, qt_master, mock_app_actions):
        from muse.utils.app_info_cache import app_info_cache
        app_info_cache.set(TRACK_EXCLUSIONS_KEY, ["JINGLE", "ADVERT"])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)
        items = [win._exclusions_list.item(i).text()
                 for i in range(win._exclusions_list.count())]
        assert items == ["JINGLE", "ADVERT"]
        _close_clean(win)

    def test_empty_cache_shows_empty_list(self, qapp, qt_master, mock_app_actions):
        from muse.utils.app_info_cache import app_info_cache
        app_info_cache.set(TRACK_EXCLUSIONS_KEY, [])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)
        assert win._exclusions_list.count() == 0
        _close_clean(win)


# ---------------------------------------------------------------------------
# Playlist Options tab — add
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestPlaylistOptionsTabAdd:
    def test_add_via_button(self, qapp, qt_master, mock_app_actions):
        from muse.utils.app_info_cache import app_info_cache
        app_info_cache.set(TRACK_EXCLUSIONS_KEY, [])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)

        win._exclusion_entry.setText("PROMO")
        win._add_exclusion()
        QApplication.processEvents()

        items = [win._exclusions_list.item(i).text()
                 for i in range(win._exclusions_list.count())]
        assert "PROMO" in items
        _close_clean(win)

    def test_add_via_return_key(self, qapp, qt_master, mock_app_actions):
        from muse.utils.app_info_cache import app_info_cache
        app_info_cache.set(TRACK_EXCLUSIONS_KEY, [])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)

        win._exclusion_entry.setText("JINGLE")
        QTest.keyClick(win._exclusion_entry, Qt.Key.Key_Return)
        QApplication.processEvents()

        items = [win._exclusions_list.item(i).text()
                 for i in range(win._exclusions_list.count())]
        assert "JINGLE" in items
        _close_clean(win)

    def test_entry_cleared_after_add(self, qapp, qt_master, mock_app_actions):
        from muse.utils.app_info_cache import app_info_cache
        app_info_cache.set(TRACK_EXCLUSIONS_KEY, [])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)

        win._exclusion_entry.setText("PROMO")
        win._add_exclusion()

        assert win._exclusion_entry.text() == ""
        _close_clean(win)

    def test_duplicate_not_added(self, qapp, qt_master, mock_app_actions):
        from muse.utils.app_info_cache import app_info_cache
        app_info_cache.set(TRACK_EXCLUSIONS_KEY, ["TTS"])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)

        win._exclusion_entry.setText("TTS")
        win._add_exclusion()

        assert win._exclusions_list.count() == 1
        _close_clean(win)

    def test_empty_string_not_added(self, qapp, qt_master, mock_app_actions):
        from muse.utils.app_info_cache import app_info_cache
        app_info_cache.set(TRACK_EXCLUSIONS_KEY, [])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)

        win._exclusion_entry.setText("   ")
        win._add_exclusion()

        assert win._exclusions_list.count() == 0
        _close_clean(win)


# ---------------------------------------------------------------------------
# Playlist Options tab — remove
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestPlaylistOptionsTabRemove:
    def test_remove_selected_entry(self, qapp, qt_master, mock_app_actions):
        from muse.utils.app_info_cache import app_info_cache
        app_info_cache.set(TRACK_EXCLUSIONS_KEY, ["TTS", "JINGLE"])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)

        win._exclusions_list.setCurrentRow(0)
        win._remove_exclusion()
        QApplication.processEvents()

        items = [win._exclusions_list.item(i).text()
                 for i in range(win._exclusions_list.count())]
        assert "TTS" not in items
        assert "JINGLE" in items
        _close_clean(win)

    def test_remove_with_nothing_selected_is_safe(self, qapp, qt_master, mock_app_actions):
        from muse.utils.app_info_cache import app_info_cache
        app_info_cache.set(TRACK_EXCLUSIONS_KEY, ["TTS"])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)

        win._exclusions_list.clearSelection()
        win._remove_exclusion()  # must not raise

        assert win._exclusions_list.count() == 1
        _close_clean(win)


# ---------------------------------------------------------------------------
# Playlist Options tab — save
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestPlaylistOptionsTabSave:
    def test_save_persists_exclusions_to_cache(self, qapp, qt_master, mock_app_actions, monkeypatch):
        from muse.utils.app_info_cache import app_info_cache
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "save_config", lambda: True)

        app_info_cache.set(TRACK_EXCLUSIONS_KEY, [])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)

        win._exclusion_entry.setText("PROMO")
        win._add_exclusion()
        win._exclusion_entry.setText("JINGLE")
        win._add_exclusion()

        win.save_config()
        QApplication.processEvents()

        saved = app_info_cache.get(TRACK_EXCLUSIONS_KEY, [])
        assert "PROMO" in saved
        assert "JINGLE" in saved
        _close_clean(win)

    def test_save_with_empty_list_clears_cache(self, qapp, qt_master, mock_app_actions, monkeypatch):
        from muse.utils.app_info_cache import app_info_cache
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "save_config", lambda: True)

        app_info_cache.set(TRACK_EXCLUSIONS_KEY, ["TTS"])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_playlist_options(win)

        win._exclusions_list.setCurrentRow(0)
        win._remove_exclusion()

        win.save_config()
        QApplication.processEvents()

        saved = app_info_cache.get(TRACK_EXCLUSIONS_KEY, ["sentinel"])
        assert saved == []
        _close_clean(win)

    def test_save_preserves_existing_entries_unchanged(self, qapp, qt_master, mock_app_actions, monkeypatch):
        """Saving without modifying the list must round-trip the existing entries."""
        from muse.utils.app_info_cache import app_info_cache
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "save_config", lambda: True)

        app_info_cache.set(TRACK_EXCLUSIONS_KEY, ["TTS"])
        win = _open_window(qt_master, mock_app_actions)
        win.save_config()
        QApplication.processEvents()

        assert app_info_cache.get(TRACK_EXCLUSIONS_KEY) == ["TTS"]
        _close_clean(win)


# ---------------------------------------------------------------------------
# General tab — Language Learning list — loading
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestGeneralTabLanguageLearningLoading:
    def test_tab_exists(self, qapp, qt_master, mock_app_actions):
        win = _open_window(qt_master, mock_app_actions)
        labels = [win.notebook.tabText(i) for i in range(win.notebook.count())]
        assert any(_("General") in t for t in labels)
        _close_clean(win)

    def test_existing_languages_loaded_on_open(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "muse_language_learning_languages", [
            {"language_code": "de", "level": "intermediate"},
            {"language_code": "fr", "level": "beginner"},
        ])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_general(win)
        items = [win._language_learning_list.item(i).text()
                 for i in range(win._language_learning_list.count())]
        assert items == ["de: intermediate", "fr: beginner"]
        _close_clean(win)

    def test_empty_list_shows_empty(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "muse_language_learning_languages", [])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_general(win)
        assert win._language_learning_list.count() == 0
        _close_clean(win)


# ---------------------------------------------------------------------------
# General tab — Language Learning list — add
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestGeneralTabLanguageLearningAdd:
    def test_add_via_button(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "muse_language_learning_languages", [])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_general(win)

        idx = win._language_learning_code_combo.findText("es")
        win._language_learning_code_combo.setCurrentIndex(idx)
        win._language_learning_level_entry.setText("beginner")
        win._add_language_learning_entry()
        QApplication.processEvents()

        items = [win._language_learning_list.item(i).text()
                 for i in range(win._language_learning_list.count())]
        assert "es: beginner" in items
        _close_clean(win)

    def test_default_level_when_blank(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "muse_language_learning_languages", [])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_general(win)

        idx = win._language_learning_code_combo.findText("it")
        win._language_learning_code_combo.setCurrentIndex(idx)
        win._language_learning_level_entry.setText("")
        win._add_language_learning_entry()

        items = [win._language_learning_list.item(i).text()
                 for i in range(win._language_learning_list.count())]
        assert "it: intermediate" in items
        _close_clean(win)

    def test_duplicate_code_not_added(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "muse_language_learning_languages", [
            {"language_code": "de", "level": "intermediate"},
        ])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_general(win)

        idx = win._language_learning_code_combo.findText("de")
        win._language_learning_code_combo.setCurrentIndex(idx)
        win._language_learning_level_entry.setText("advanced")
        win._add_language_learning_entry()

        assert win._language_learning_list.count() == 1
        _close_clean(win)


# ---------------------------------------------------------------------------
# General tab — Language Learning list — remove
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestGeneralTabLanguageLearningRemove:
    def test_remove_selected_entry(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "muse_language_learning_languages", [
            {"language_code": "de", "level": "intermediate"},
            {"language_code": "fr", "level": "beginner"},
        ])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_general(win)

        win._language_learning_list.setCurrentRow(0)
        win._remove_language_learning_entry()
        QApplication.processEvents()

        items = [win._language_learning_list.item(i).text()
                 for i in range(win._language_learning_list.count())]
        assert "de: intermediate" not in items
        assert "fr: beginner" in items
        _close_clean(win)

    def test_remove_with_nothing_selected_is_safe(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "muse_language_learning_languages", [
            {"language_code": "de", "level": "intermediate"},
        ])
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_general(win)

        win._language_learning_list.clearSelection()
        win._remove_language_learning_entry()  # must not raise

        assert win._language_learning_list.count() == 1
        _close_clean(win)


# ---------------------------------------------------------------------------
# General tab — Language Learning list — save
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestGeneralTabLanguageLearningSave:
    def test_save_persists_languages_to_config(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "muse_language_learning_languages", [])
        monkeypatch.setattr(cfg_mod.config, "save_config", lambda: True)
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_general(win)

        idx = win._language_learning_code_combo.findText("de")
        win._language_learning_code_combo.setCurrentIndex(idx)
        win._language_learning_level_entry.setText("intermediate")
        win._add_language_learning_entry()

        win.save_config()
        QApplication.processEvents()

        assert cfg_mod.config.muse_language_learning_languages == [
            {"language_code": "de", "level": "intermediate"},
        ]
        _close_clean(win)

    def test_save_with_empty_list_disables_feature(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "muse_language_learning_languages", [
            {"language_code": "de", "level": "intermediate"},
        ])
        monkeypatch.setattr(cfg_mod.config, "save_config", lambda: True)
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_general(win)

        win._language_learning_list.setCurrentRow(0)
        win._remove_language_learning_entry()

        win.save_config()
        QApplication.processEvents()

        assert cfg_mod.config.muse_language_learning_languages == []
        _close_clean(win)


# ---------------------------------------------------------------------------
# Signal-bridge regression: toast slot runs on the main thread
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestToastSignalBridgeMainThread:
    """
    Verify that a signal-based toast implementation (the fix applied to
    MainWindow.toast) delivers the _do_toast slot on the main thread even
    when toast() is called from a background thread.

    Without the bridge, creating a QMessageBox directly from a background
    thread raises:
        QObject::setParent: Cannot set parent, new parent is in a different thread
    """

    def test_slot_runs_on_main_thread_when_called_from_worker(self, qapp):
        from PySide6.QtCore import QObject, Signal

        class ToastBridge(QObject):
            _sig = Signal(str)

            def __init__(self):
                super().__init__()
                self.received: list = []
                self.slot_threads: list = []
                self._sig.connect(self._on_toast)

            def toast(self, message: str) -> None:
                self._sig.emit(message)

            def _on_toast(self, message: str) -> None:
                self.received.append(message)
                self.slot_threads.append(threading.current_thread())

        bridge = ToastBridge()
        errors: list = []

        def worker():
            try:
                bridge.toast("3 track(s) excluded from playlist by filters")
            except Exception as exc:
                errors.append(exc)

        t = threading.Thread(target=worker, name="playback-worker")
        t.start()
        t.join(timeout=5.0)
        QApplication.processEvents()

        assert not errors, f"toast() raised from background thread: {errors}"
        assert len(bridge.received) == 1
        assert "3" in bridge.received[0]
        assert bridge.slot_threads[0] is threading.main_thread(), (
            "_on_toast (the slot) must execute on the main thread"
        )


# ---------------------------------------------------------------------------
# Audio tab — main artist tie-break setting
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestMainArtistPreferenceSetting:
    KEY = "main_artist_prefers_last_segment"

    def test_checkbox_is_registered_and_reflects_config(self, qapp, qt_master, mock_app_actions):
        cfg_mod = importlib.import_module("muse.utils.config")
        cfg_mod.config.set_config_value(self.KEY, False)

        win = _open_window(qt_master, mock_app_actions)

        assert self.KEY in win.config_vars, "setting has no widget, so it is only editable by hand"
        widget, kind = win.config_vars[self.KEY]
        assert kind == "checkbox"
        assert widget.isChecked() is False

    def test_toggling_the_checkbox_saves_the_preference(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "save_config", lambda: True)
        cfg_mod.config.set_config_value(self.KEY, False)

        win = _open_window(qt_master, mock_app_actions)
        widget, _kind = win.config_vars[self.KEY]
        widget.setChecked(True)

        win.save_config()
        QApplication.processEvents()

        assert cfg_mod.config.get_config_value(self.KEY) is True


# ---------------------------------------------------------------------------
# Audio tab — album artwork propagation setting
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestAutoFixAlbumArtworkSetting:
    KEY = "auto_fix_album_artwork"

    def test_checkbox_is_registered_and_reflects_config(self, qapp, qt_master, mock_app_actions):
        cfg_mod = importlib.import_module("muse.utils.config")
        cfg_mod.config.set_config_value(self.KEY, False)

        win = _open_window(qt_master, mock_app_actions)

        assert self.KEY in win.config_vars, "setting has no widget, so it is only editable by hand"
        widget, kind = win.config_vars[self.KEY]
        assert kind == "checkbox"
        assert widget.isChecked() is False

    def test_defaults_to_off(self, qapp, qt_master, mock_app_actions):
        """This one writes to files in the library, so it must be opt-in."""
        cfg_mod = importlib.import_module("muse.utils.config")
        assert cfg_mod.Config().auto_fix_album_artwork is False

    def test_toggling_the_checkbox_saves_the_preference(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "save_config", lambda: True)
        cfg_mod.config.set_config_value(self.KEY, False)

        win = _open_window(qt_master, mock_app_actions)
        widget, _kind = win.config_vars[self.KEY]
        widget.setChecked(True)

        win.save_config()
        QApplication.processEvents()

        assert cfg_mod.config.get_config_value(self.KEY) is True


@pytest.mark.ui
class TestSearchEmbeddingRankingSetting:
    KEY = "search_enable_embedding_ranking"

    def test_checkbox_is_registered_and_reflects_config(self, qapp, qt_master, mock_app_actions):
        cfg_mod = importlib.import_module("muse.utils.config")
        cfg_mod.config.set_config_value(self.KEY, True)

        win = _open_window(qt_master, mock_app_actions)

        assert self.KEY in win.config_vars, "setting has no widget, so it is only editable by hand"
        widget, kind = win.config_vars[self.KEY]
        assert kind == "checkbox"
        assert widget.isChecked() is True
        _close_clean(win)

    def test_defaults_to_on(self, qapp, qt_master, mock_app_actions):
        cfg_mod = importlib.import_module("muse.utils.config")
        assert cfg_mod.Config().search_enable_embedding_ranking is True

    def test_unchecking_saves_the_preference(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "save_config", lambda: True)
        cfg_mod.config.set_config_value(self.KEY, True)

        win = _open_window(qt_master, mock_app_actions)
        widget, _kind = win.config_vars[self.KEY]
        widget.setChecked(False)

        win.save_config()
        QApplication.processEvents()

        assert cfg_mod.config.get_config_value(self.KEY) is False


@pytest.mark.ui
class TestAffinityPreferenceSetting:
    KEY = "affinity_preference"

    def test_combo_is_registered_and_reflects_config(self, qapp, qt_master, mock_app_actions):
        from muse.core.track_affinity import AFFINITY_OFF
        cfg_mod = importlib.import_module("muse.utils.config")
        cfg_mod.config.set_config_value(self.KEY, AFFINITY_OFF)

        win = _open_window(qt_master, mock_app_actions)

        assert self.KEY in win.config_vars, "setting has no widget, so it is only editable by hand"
        widget, kind = win.config_vars[self.KEY]
        assert kind == "combo_value"
        assert widget.currentData() == AFFINITY_OFF

    def test_defaults_to_an_active_preference(self, qapp, qt_master, mock_app_actions):
        """The ordering should work without being configured first."""
        from muse.core.track_affinity import AFFINITY_OFF
        cfg_mod = importlib.import_module("muse.utils.config")
        assert cfg_mod.Config().affinity_preference != AFFINITY_OFF

    def test_a_replaced_state_falls_back_to_the_default(self, qapp, qt_master, mock_app_actions):
        """"similar" and "varied" were the states this setting used to have, so a
        config written before the change must not land on nothing."""
        cfg_mod = importlib.import_module("muse.utils.config")
        cfg_mod.config.set_config_value(self.KEY, "varied")

        win = _open_window(qt_master, mock_app_actions)
        widget, _kind = win.config_vars[self.KEY]

        assert widget.currentIndex() == 0

    def test_stored_value_is_not_the_visible_label(self, qapp, qt_master, mock_app_actions):
        """The labels are translated; the stored value must not vary by language."""
        from muse.core.track_affinity import AFFINITY_PREFERENCES
        win = _open_window(qt_master, mock_app_actions)
        widget, _kind = win.config_vars[self.KEY]

        values = [widget.itemData(i) for i in range(widget.count())]
        assert sorted(values) == sorted(AFFINITY_PREFERENCES)
        assert widget.currentData() != widget.currentText()

    def test_selecting_a_preference_saves_its_value(self, qapp, qt_master, mock_app_actions, monkeypatch):
        from muse.core.track_affinity import AFFINITY_OFF, AFFINITY_ON
        cfg_mod = importlib.import_module("muse.utils.config")
        monkeypatch.setattr(cfg_mod.config, "save_config", lambda: True)
        cfg_mod.config.set_config_value(self.KEY, AFFINITY_ON)

        win = _open_window(qt_master, mock_app_actions)
        widget, _kind = win.config_vars[self.KEY]
        widget.setCurrentIndex(widget.findData(AFFINITY_OFF))

        win.save_config()
        QApplication.processEvents()

        assert cfg_mod.config.get_config_value(self.KEY) == AFFINITY_OFF

    def test_an_unrecognised_stored_value_falls_back_to_the_first_option(
            self, qapp, qt_master, mock_app_actions):
        cfg_mod = importlib.import_module("muse.utils.config")
        cfg_mod.config.set_config_value(self.KEY, "nonsense")

        win = _open_window(qt_master, mock_app_actions)
        widget, _kind = win.config_vars[self.KEY]

        assert widget.currentIndex() == 0


# ---------------------------------------------------------------------------
# General tab — interface language, and settings that used to be file-only
# ---------------------------------------------------------------------------

@pytest.mark.ui
class TestInterfaceLanguageSetting:
    def test_combo_stores_a_language_code(self, qapp, qt_master, mock_app_actions):
        win = _open_window(qt_master, mock_app_actions)
        _switch_to_general(win)
        widget, kind = win.config_vars["locale"]
        assert kind == "combo_value"
        codes = [widget.itemData(i) for i in range(widget.count())]
        assert {"en", "de", "es", "fr", "it", "pt", "ru"} <= set(codes)
        assert widget.currentData() == importlib.import_module("muse.utils.config").config.locale
        assert widget.currentText() != widget.currentData()
        _close_clean(win)

    def test_saving_switches_the_installed_language(self, qapp, qt_master, mock_app_actions, monkeypatch):
        from lib.translations import I18N
        cfg_mod = importlib.import_module("muse.utils.config")
        previous = cfg_mod.config.locale
        target = "es" if previous != "es" else "fr"
        installed = []
        monkeypatch.setattr(I18N, "install_locale", lambda locale, verbose=True: installed.append(locale))
        monkeypatch.setattr(cfg_mod.config, "save_config", lambda: True)

        win = _open_window(qt_master, mock_app_actions)
        widget, _kind = win.config_vars["locale"]
        widget.setCurrentIndex(widget.findData(target))
        win.save_config()
        QApplication.processEvents()

        assert cfg_mod.config.locale == target
        assert installed == [target]
        cfg_mod.config.set_config_value("locale", previous)
        cfg_mod.config.clear_changes()
        _close_clean(win)


@pytest.mark.ui
class TestFileOnlySettingsAreEditable:
    def test_controls_exist_for_settings_that_had_no_widget(self, qapp, qt_master, mock_app_actions):
        win = _open_window(qt_master, mock_app_actions)
        for key in (
            "debug",
            "auto_fix_vlc_plugin_cache",
            "show_videos_in_main_window",
            "play_count_threshold_ratio",
            "search_enable_semantic_recall",
            "lastfm_api_key",
            "library_extender_key",
            "reddit_client_id",
            "bluesky_handle",
            "mastodon_instance",
            "social_max_rejection_ratio",
            "radio_watchlist_enabled",
            "llm_thinking_budget_chars",
            "prompts_directory",
        ):
            assert key in win.config_vars, key
        for key in (
            "directories",
            "search_semantic_fields",
            "reddit_subreddits",
            "bluesky_feeds",
            "bluesky_languages",
            "mastodon_languages",
            "radio_novelty_non_track_patterns",
            "news_api_source_trustworthiness",
        ):
            assert key in win._list_editors, key
        assert win._muse_inputs
        assert "language_learning" in win._tts_topic_checks
        _close_clean(win)

    def test_adding_a_library_directory_is_saved(self, qapp, qt_master, mock_app_actions, monkeypatch):
        cfg_mod = importlib.import_module("muse.utils.config")
        previous = list(cfg_mod.config.directories or [])
        monkeypatch.setattr(cfg_mod.config, "save_config", lambda: True)

        win = _open_window(qt_master, mock_app_actions)
        listing, kind = win._list_editors["directories"]
        assert kind == "list"
        listing.addItem("/tmp/muse-test-music")
        win.save_config()
        QApplication.processEvents()

        assert "/tmp/muse-test-music" in cfg_mod.config.directories
        cfg_mod.config.set_config_value("directories", previous)
        cfg_mod.config.clear_changes()
        _close_clean(win)

    def test_invalid_coqui_path_is_shown(self, qapp, qt_master, mock_app_actions):
        cfg_mod = importlib.import_module("muse.utils.config")
        previous_attr = cfg_mod.config.coqui_tts_location
        previous_raw = cfg_mod.config.dict.get("coqui_tts_location")
        cfg_mod.config.coqui_tts_location = ""
        cfg_mod.config.dict["coqui_tts_location"] = "~/repos/TTS"
        try:
            win = _open_window(qt_master, mock_app_actions)
            assert win.config_vars["coqui_tts_location"][0].text() == "~/repos/TTS"
            _close_clean(win)
        finally:
            cfg_mod.config.coqui_tts_location = previous_attr
            if previous_raw is None:
                cfg_mod.config.dict.pop("coqui_tts_location", None)
            else:
                cfg_mod.config.dict["coqui_tts_location"] = previous_raw
