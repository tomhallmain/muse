"""Tests for src/muse/utils/llm_secrets.py, with a dict in place of the encrypted
store."""

from types import SimpleNamespace

import pytest

from muse.utils import llm_secrets
from muse.utils.config import config
from muse.utils.llm_secrets import get_llm_api_key, set_llm_api_key


@pytest.fixture(autouse=True)
def _empty_store(monkeypatch):
    """A dict in place of the encrypted store, and no writes to config.json."""
    store = {}

    def save(_service, _app, key_id, value):
        store[key_id] = value
        return True

    monkeypatch.setattr("lib.encryptor.store_encrypted_password", save)
    monkeypatch.setattr("lib.encryptor.retrieve_encrypted_password", lambda _s, _a, key_id: store.get(key_id))
    monkeypatch.setattr("lib.encryptor.delete_stored_password", lambda _s, _a, key_id: store.pop(key_id, None))
    monkeypatch.setattr(config, "llm_api_key", "")
    monkeypatch.setattr(config, "dict", dict(config.dict))
    monkeypatch.setattr(config, "changed_values", set())
    monkeypatch.setattr(config, "save_config", lambda: True)
    llm_secrets.forget_cached_api_key()
    yield store
    llm_secrets.forget_cached_api_key()


def test_other_config_objects_supply_their_own_key():
    assert get_llm_api_key(SimpleNamespace(llm_api_key="sk-test")) == "sk-test"
    assert get_llm_api_key(SimpleNamespace()) == ""


def test_no_key_is_an_empty_string():
    assert get_llm_api_key() == ""


def test_stored_key_is_read_back(_empty_store):
    assert set_llm_api_key(" sk-1 ")
    assert _empty_store == {"llm_api_key": "sk-1"}
    llm_secrets.forget_cached_api_key()
    assert get_llm_api_key() == "sk-1"


def test_empty_value_deletes_the_key(_empty_store):
    set_llm_api_key("sk-1")
    assert set_llm_api_key("")
    assert _empty_store == {}
    assert get_llm_api_key() == ""


def test_key_in_config_moves_into_the_store(_empty_store, monkeypatch):
    monkeypatch.setattr(config, "llm_api_key", "sk-plain")
    assert get_llm_api_key() == "sk-plain"
    assert _empty_store == {"llm_api_key": "sk-plain"}
    assert config.llm_api_key == "" and config.dict["llm_api_key"] == ""
    assert get_llm_api_key() == "sk-plain"


def test_key_stays_in_config_when_the_store_fails(monkeypatch):
    monkeypatch.setattr("lib.encryptor.store_encrypted_password", lambda *_a: False)
    monkeypatch.setattr(config, "llm_api_key", "sk-plain")
    assert get_llm_api_key() == "sk-plain"
    assert config.llm_api_key == "sk-plain"
    assert set_llm_api_key("sk-2") is False
