"""The LLM server's API key, kept in the encrypted password store rather
than in config.json.

A key found in config.json (entered by hand) is moved into the store on first
use and removed from the file. The decrypted key is held in memory after the
first read, since every LLM request asks for it.
"""

from __future__ import annotations

import threading
from typing import Optional

from utils.globals import AppInfo
from utils.logging_setup import get_logger
from utils.translations import I18N

_ = I18N._

logger = get_logger(__name__)

# Also the name of the config.json key that may hold it.
LLM_API_KEY_ID = "llm_api_key"

_lock = threading.Lock()
_cached: Optional[str] = None


def get_llm_api_key(config_obj=None) -> str:
    """The API key: from the store for the global config, else the config
    object's own value."""
    global _cached
    from utils.config import config

    c = config if config_obj is None else config_obj
    if c is not config:
        return getattr(c, LLM_API_KEY_ID, "") or ""
    with _lock:
        plaintext = (getattr(c, LLM_API_KEY_ID, "") or "").strip()
        if plaintext:
            _move_into_store(c, plaintext)
            return plaintext
        if _cached is None:
            _cached = _read_store()
        return _cached


def set_llm_api_key(value: str) -> bool:
    """Store *value*, or delete the stored key when it is empty. False when
    the store could not be written."""
    value = (value or "").strip()
    with _lock:
        return _write_store(value)


def forget_cached_api_key() -> None:
    """Read the store again on the next request (tests)."""
    global _cached
    with _lock:
        _cached = None


def _read_store() -> str:
    from utils.encryptor import retrieve_encrypted_password

    return retrieve_encrypted_password(AppInfo.SERVICE_NAME, AppInfo.APP_IDENTIFIER, LLM_API_KEY_ID) or ""


def _write_store(value: str) -> bool:
    """Called with _lock held."""
    global _cached
    from utils.encryptor import delete_stored_password, store_encrypted_password

    try:
        if value:
            if not store_encrypted_password(
                    AppInfo.SERVICE_NAME, AppInfo.APP_IDENTIFIER, LLM_API_KEY_ID, value):
                logger.error(_("Could not store the LLM API key"))
                return False
        else:
            delete_stored_password(AppInfo.SERVICE_NAME, AppInfo.APP_IDENTIFIER, LLM_API_KEY_ID)
    except Exception as e:
        logger.error(_("Could not store the LLM API key: {0}").format(e))
        return False
    _cached = value
    return True


def _move_into_store(c, plaintext: str) -> None:
    """Called with _lock held. The key stays in config.json if the store
    cannot be written."""
    if not _write_store(plaintext):
        return
    c.set_config_value(LLM_API_KEY_ID, "")
    if c.save_config():
        logger.info(_("The LLM API key was moved from config.json into encrypted storage"))
    else:
        logger.warning(_("The LLM API key is now stored encrypted, but could not be removed from config.json"))
