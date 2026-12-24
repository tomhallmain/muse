"""UI tests for the LLM tab of ConfigurationWindow. No server is contacted."""

import time
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QLineEdit

from extensions.llm import HealthStatus, LLMResponseException
from muse.utils.config import config
from lib.translations import I18N

_ = I18N._

_MODULE = "muse.ui.configuration_window"
_REMOTE = "https://api.example.com/v1"


@pytest.fixture
def stored_keys(monkeypatch):
    """The values given to set_llm_api_key; the store starts out empty."""
    saved = []
    monkeypatch.setattr(f"{_MODULE}.get_llm_api_key", lambda: "")
    monkeypatch.setattr(f"{_MODULE}.set_llm_api_key", lambda value: saved.append(value) or True)
    return saved


@pytest.fixture
def win(qapp, qt_master, mock_app_actions, monkeypatch, stored_keys):
    from muse.ui.configuration_window import ConfigurationWindow

    monkeypatch.setattr(config, "dict", dict(config.dict))
    for key, value in {
        "llm_backend": "ollama", "llm_base_url": "", "llm_api_key": "", "llm_model_name": "",
        "llm_scoring_model": "", "llm_timeout_seconds": 180.0, "llm_scoring_timeout_seconds": 30.0,
        "llm_max_concurrent_requests": 1, "llm_context_length": 0, "llm_keep_alive": "",
        "llm_daily_request_limit": 0, "llm_thinking_budget_chars": None,
        "llm_stream_redundancy": False, "llm_track_prompts_and_responses": False,
    }.items():
        monkeypatch.setattr(config, key, value)
    monkeypatch.setattr(config, "save_config", lambda: True)
    window = ConfigurationWindow(qt_master, mock_app_actions)
    window.alerts = []
    window.app_actions = SimpleNamespace(
        toast=lambda *_a, **_k: None,
        alert=lambda title, message, **_k: window.alerts.append((title, message)),
    )
    yield window
    config.clear_changes()
    window.close()
    QApplication.processEvents()


def _set_backend(win, value):
    win._llm_backend_combo.setCurrentIndex(win._llm_backend_combo.findData(value))


def _run_test(win, monkeypatch, client):
    monkeypatch.setattr(f"{_MODULE}.LLMClient", lambda settings: client)
    win._test_llm_connection()
    deadline = time.monotonic() + 5
    while not win._llm_test_button.isEnabled() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    assert win._llm_test_button.isEnabled()
    return win._llm_test_label.text()


def _client(reachable=True, models=(), detail=""):
    def list_models():
        if isinstance(models, Exception):
            raise models
        return list(models)

    return SimpleNamespace(
        health=lambda use_cache: HealthStatus(reachable, reachable, detail), list_models=list_models)


@pytest.mark.ui
class TestLLMTab:
    def test_streaming_checkbox_is_gone_and_key_is_masked(self, win):
        assert "llm_use_streaming" not in win.config_vars
        assert "llm_api_key" not in win.config_vars
        assert win._llm_api_key_entry.echoMode() == QLineEdit.EchoMode.Password

    def test_placeholder_follows_the_backend(self, win):
        assert win._llm_url_entry.placeholderText().endswith(":11434")
        _set_backend(win, "anthropic")
        assert "anthropic" in win._llm_url_entry.placeholderText()

    def test_values_are_saved_with_their_types(self, win):
        _set_backend(win, "openai_compatible")
        win.config_vars["llm_model_name"][0].setEditText("big")
        win.config_vars["llm_scoring_model"][0].setEditText("small")
        win.config_vars["llm_timeout_seconds"][0].setText("60")
        win.config_vars["llm_context_length"][0].setText("8192")
        win.save_config()
        assert (config.llm_backend, config.llm_model_name, config.llm_scoring_model) == (
            "openai_compatible", "big", "small")
        assert config.llm_timeout_seconds == 60.0
        assert config.llm_context_length == 8192
        assert win.alerts == []

    @pytest.mark.parametrize("key, text", [
        ("llm_timeout_seconds", "soon"),
        ("llm_timeout_seconds", "0"),
        ("llm_timeout_seconds", "inf"),
        ("llm_daily_request_limit", "-1"),
        ("llm_context_length", ""),
        ("llm_thinking_budget_chars", "many"),
    ])
    def test_invalid_number_stops_the_save(self, win, key, text):
        win.config_vars["llm_model_name"][0].setEditText("changed")
        win.config_vars[key][0].setText(text)
        win.save_config()
        assert config.llm_model_name == ""
        assert len(win.alerts) == 1

    def test_only_a_changed_api_key_is_stored(self, win, stored_keys):
        win.save_config()
        assert stored_keys == []
        win._llm_api_key_entry.setText(" sk-1 ")
        win.save_config()
        assert stored_keys == ["sk-1"]
        assert config.llm_api_key == ""

    def test_failure_to_store_the_key_is_reported(self, win, monkeypatch):
        monkeypatch.setattr(f"{_MODULE}.set_llm_api_key", lambda _value: False)
        win._llm_api_key_entry.setText("sk-1")
        win.save_config()
        assert [title for title, _message in win.alerts] == [_("API Key Not Saved")]

    def test_new_remote_server_is_announced_once(self, win):
        win._llm_url_entry.setText(_REMOTE)
        win.config_vars["llm_model_name"][0].setEditText("m")
        win.save_config()
        win.save_config()
        assert len(win.alerts) == 1
        assert _REMOTE in win.alerts[0][1]

    def test_remote_server_without_a_model_name_is_reported_each_time(self, win):
        win._llm_url_entry.setText(_REMOTE)
        win.save_config()
        win.save_config()
        assert len(win.alerts) == 2


@pytest.mark.ui
class TestConnectionTest:
    def test_models_are_offered_and_the_entered_name_is_kept(self, win, monkeypatch):
        combo = win.config_vars["llm_model_name"][0]
        combo.setEditText("mine")
        text = _run_test(win, monkeypatch, _client(models=["a", "b"]))
        assert "a, b" in text
        assert [combo.itemText(i) for i in range(combo.count())] == ["a", "b"]
        assert combo.currentText() == "mine"
        assert win.config_vars["llm_scoring_model"][0].currentText() == ""

    def test_unreachable_server(self, win, monkeypatch):
        text = _run_test(win, monkeypatch, _client(reachable=False, detail="refused"))
        assert text == _("Not reachable: {0}").format("refused")

    def test_server_that_lists_no_models(self, win, monkeypatch):
        text = _run_test(win, monkeypatch, _client(models=LLMResponseException("no list")))
        assert "no list" in text

    def test_invalid_reply_does_not_leave_the_button_disabled(self, win, monkeypatch):
        text = _run_test(win, monkeypatch, SimpleNamespace())
        assert text.startswith(_("Test failed: {0}").format(""))
