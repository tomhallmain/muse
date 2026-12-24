"""Builds LLM settings and clients from Muse's configuration.

extensions.llm takes its settings as an argument; this module is the one
place that reads the llm_* config keys for it.
"""

from __future__ import annotations

import threading
from typing import Dict, Optional, Tuple

from extensions.llm import LLMClient, LLMSettings, LLMUnavailable, reset_shared_state
from extensions.llm.settings import BACKEND_OLLAMA
from lib.app_paths import cache_dir
from muse.utils.llm_secrets import get_llm_api_key
from lib.translations import I18N

_ = I18N._

# What a request is for. Each purpose counts its own failures, so one going
# quiet does not take the others offline.
PURPOSE_MUSE = "muse"
PURPOSE_EXTENSION_MANAGER = "extension_manager"
PURPOSE_TRACK_AFFINITY = "track_affinity"
PURPOSES = (PURPOSE_MUSE, PURPOSE_EXTENSION_MANAGER, PURPOSE_TRACK_AFFINITY)

# Names the application to LLM servers, including hosted ones.
USER_AGENT = "Muse"

_clients_lock = threading.Lock()
_clients: Dict[str, Tuple[LLMSettings, LLMClient]] = {}


def llm_settings_from_config(purpose: str, config_obj=None) -> LLMSettings:
    """Settings for *purpose*: DJ text uses llm_model_name and
    llm_timeout_seconds, the other purposes the scoring model and timeout.
    Raises LLMUnavailable for invalid values."""
    if purpose not in PURPOSES:
        raise ValueError(f"Unknown LLM purpose: {purpose!r}")
    if config_obj is None:
        from muse.utils.config import config as config_obj
    c = config_obj
    model = getattr(c, "llm_model_name", "") or ""
    if purpose == PURPOSE_MUSE:
        timeout = getattr(c, "llm_timeout_seconds", 180.0)
    else:
        model = (getattr(c, "llm_scoring_model", "") or "").strip() or model
        timeout = getattr(c, "llm_scoring_timeout_seconds", 30.0)
    try:
        return LLMSettings(
            user_agent=USER_AGENT,
            backend=getattr(c, "llm_backend", "") or BACKEND_OLLAMA,
            base_url=getattr(c, "llm_base_url", "") or None,
            api_key=get_llm_api_key(c),
            model=model,
            timeout_seconds=timeout,
            max_concurrent_requests=getattr(c, "llm_max_concurrent_requests", 1),
            context_length=getattr(c, "llm_context_length", None),
            keep_alive=getattr(c, "llm_keep_alive", ""),
            daily_request_limit=getattr(c, "llm_daily_request_limit", 0),
            stream_redundancy=getattr(c, "llm_stream_redundancy", False),
            thinking_budget_chars=getattr(c, "llm_thinking_budget_chars", None),
            track_prompts_and_responses=getattr(c, "llm_track_prompts_and_responses", False),
            history_dir=cache_dir(),
            state_key=purpose,
        )
    except (TypeError, ValueError) as e:
        raise LLMUnavailable(_("The LLM configuration is invalid: {0}").format(e)) from e


def get_llm_client(purpose: str, config_obj=None) -> LLMClient:
    """The shared client for *purpose*, rebuilt when its settings change.

    Raises LLMUnavailable when the configuration is invalid."""
    settings = llm_settings_from_config(purpose, config_obj)
    with _clients_lock:
        cached = _clients.get(purpose)
        if cached is not None and cached[0] == settings:
            return cached[1]
        if cached is not None:
            # Failure counts and health belong to the old server or model.
            reset_shared_state()
        client = LLMClient(settings)
        _clients[purpose] = (settings, client)
        return client


def clear_llm_clients() -> None:
    with _clients_lock:
        _clients.clear()
    reset_shared_state()
