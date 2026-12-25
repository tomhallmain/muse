"""Tests for src/muse/utils/llm_config.py, with a stand-in config object."""

from types import SimpleNamespace

import pytest

from extensions.llm import LLMUnavailable
from muse.utils.llm_config import (
    PURPOSE_EXTENSION_MANAGER,
    PURPOSE_MUSE,
    PURPOSE_TRACK_AFFINITY,
    get_llm_client,
    llm_settings_from_config,
)


def _config(**overrides):
    values = dict(llm_model_name="shared", llm_stream_redundancy=False, llm_thinking_budget_chars=None)
    values.update(overrides)
    return SimpleNamespace(**values)


def test_defaults_to_local_ollama():
    s = llm_settings_from_config(PURPOSE_MUSE, _config())
    assert (s.backend, s.model) == ("ollama", "shared")
    assert s.resolved_base_url.endswith(":11434")
    assert not s.is_remote


@pytest.mark.parametrize(
    "purpose, timeout",
    [
        (PURPOSE_MUSE, 90.0),
        (PURPOSE_EXTENSION_MANAGER, 12.0),
        (PURPOSE_TRACK_AFFINITY, 12.0),
    ],
)
def test_purposes_get_their_own_timeout_and_state_key(purpose, timeout):
    s = llm_settings_from_config(
        purpose, _config(llm_timeout_seconds=90.0, llm_scoring_timeout_seconds=12.0)
    )
    assert (s.timeout_seconds, s.state_key) == (timeout, purpose)


def test_scoring_model_applies_to_scoring_only():
    c = _config(llm_scoring_model=" small ")
    assert llm_settings_from_config(PURPOSE_MUSE, c).model == "shared"
    assert llm_settings_from_config(PURPOSE_EXTENSION_MANAGER, c).model == "small"
    assert llm_settings_from_config(PURPOSE_TRACK_AFFINITY, c).model == "small"


def test_connection_values_are_passed_through():
    s = llm_settings_from_config(PURPOSE_MUSE, _config(
        llm_backend="openai_compatible", llm_base_url="https://api.example.com/v1/", llm_api_key="sk-test",
        llm_max_concurrent_requests=2, llm_daily_request_limit=50, llm_context_length=8192,
        llm_keep_alive="10m",
    ))
    assert (s.backend, s.resolved_base_url, s.api_key) == (
        "openai_compatible", "https://api.example.com/v1", "sk-test")
    assert (s.max_concurrent_requests, s.daily_request_limit) == (2, 50)
    assert (s.context_length, s.keep_alive) == (8192, "10m")
    assert s.is_remote


def test_values_are_passed_through():
    s = llm_settings_from_config(
        PURPOSE_MUSE, _config(llm_stream_redundancy=True, llm_thinking_budget_chars=4000)
    )
    assert s.stream_redundancy is True
    assert s.thinking_budget_chars == 4000
    assert s.history_dir


@pytest.mark.parametrize("override", [
    {"llm_thinking_budget_chars": "many"},
    {"llm_backend": "nope"},
    {"llm_timeout_seconds": "soon"},
    {"llm_daily_request_limit": -1},
])
def test_invalid_configuration_is_unavailable(override):
    with pytest.raises(LLMUnavailable):
        llm_settings_from_config(PURPOSE_MUSE, _config(**override))


def test_unknown_purpose_is_a_programming_error():
    with pytest.raises(ValueError):
        llm_settings_from_config("poetry", _config())


def test_client_is_reused_until_settings_change():
    c = _config()
    first = get_llm_client(PURPOSE_MUSE, c)
    assert get_llm_client(PURPOSE_MUSE, c) is first
    assert get_llm_client(PURPOSE_TRACK_AFFINITY, c) is not first
    c.llm_model_name = "other"
    assert get_llm_client(PURPOSE_MUSE, c) is not first
