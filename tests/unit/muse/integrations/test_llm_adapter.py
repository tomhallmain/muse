"""Tests for src/muse/integrations/llm_adapter.py, against a scripted fake backend."""

import threading
import time
from types import SimpleNamespace

import pytest

from extensions.llm import LLMClient, LLMResponseException, LLMSettings
from extensions.llm.client import FAILURE_THRESHOLD
from extensions.llm.types import Delta, Final
from muse.integrations.llm_adapter import _CUT_OFF_NOTE, LLM, speakable_text
from tests.unit.extensions.llm.fakes import FakeBackend, text_script


def _llm(*scripts, state_key="muse", run_context=None, on_event=None, **settings):
    settings.setdefault("model", "m")
    backend = FakeBackend(*scripts, on_event=on_event)
    client = LLMClient(LLMSettings(state_key=state_key, **settings), backend)
    return LLM(state_key, run_context=run_context, client=client), backend


def _skip_when(event):
    return SimpleNamespace(should_skip=event.is_set)


def _always_skip():
    return SimpleNamespace(should_skip=lambda: True)


# -- Text -------------------------------------------------------------------

def test_ask_returns_the_answer_without_reasoning():
    llm, backend = _llm(text_script("<think>plan</think>", "Hello ", "there."))
    result = llm.ask("q")
    assert result.response == "Hello there."
    assert (result.truncated, result.truncation_reason) == (False, "")
    assert backend.calls[0]["stream"] is True


@pytest.mark.parametrize("answer", ["", "  ", "<think>only reasoning</think>", "你好世界，今天的音乐很好听"])
def test_answer_without_speakable_text_raises(answer):
    llm, _ = _llm(text_script(answer))
    with pytest.raises(LLMResponseException):
        llm.ask("q")


def test_cut_off_note_is_removed():
    assert speakable_text("Next up is Bach.\n\n" + _CUT_OFF_NOTE) == "Next up is Bach."
    assert speakable_text(_CUT_OFF_NOTE) == ""


def test_failure_is_raised_and_counted():
    llm, _ = _llm([LLMResponseException("boom")])
    with pytest.raises(LLMResponseException):
        llm.ask("q")
    assert llm.get_failure_count() == 1
    assert llm.get_llm_penalty() == pytest.approx(0.5)
    assert not llm.is_failing()


def test_success_resets_the_failure_count():
    llm, _ = _llm([LLMResponseException("boom")], text_script("ok"))
    with pytest.raises(LLMResponseException):
        llm.ask("q")
    llm.ask("q")
    assert llm.get_failure_count() == 0
    assert llm.get_llm_penalty() == pytest.approx(1.0)


def test_requests_are_refused_after_repeated_failures():
    llm, backend = _llm(*[[LLMResponseException("boom")]] * FAILURE_THRESHOLD)
    for _attempt in range(FAILURE_THRESHOLD + 1):
        with pytest.raises(LLMResponseException):
            llm.ask("q")
    assert llm.is_failing()
    assert len(backend.calls) == FAILURE_THRESHOLD


def test_invalid_configuration_counts_as_failing():
    llm = LLM("muse", config_obj=SimpleNamespace(llm_model_name="m", llm_thinking_budget_chars="many"))
    assert llm.is_failing()
    assert llm.get_failure_count() == FAILURE_THRESHOLD
    with pytest.raises(LLMResponseException):
        llm.ask("q")


# -- System prompt ----------------------------------------------------------

@pytest.mark.parametrize("drop_rate, roles", [(0, ["system", "user"]), (1, ["user"])])
def test_system_prompt_follows_the_drop_rate(drop_rate, roles):
    llm, backend = _llm(text_script("ok"))
    llm.ask("q", system_prompt="You are a DJ.", system_prompt_drop_rate=drop_rate)
    assert [m.role for m in backend.calls[0]["req"].messages] == roles


# -- Timeouts ---------------------------------------------------------------

def test_timeout_is_always_explicit():
    """The package raises the timeout of thinking models to 300 s only for
    requests without one."""
    llm, backend = _llm(text_script("a"), text_script("b"), model="qwen3:14b", timeout_seconds=25)
    llm.ask("q")
    llm.ask("q", timeout=7)
    assert [c["timeout"] for c in backend.calls] == [25, 7]


# -- Redundancy -------------------------------------------------------------

def test_blank_thinking_budget_means_no_limit():
    script = [Delta(reasoning="x" * 20_000), Delta(text="ok"), Final("stop")]
    llm, _ = _llm(script, stream_redundancy=True)
    assert llm.ask("q").response == "ok"


def test_exceeded_thinking_budget_raises():
    script = [Delta(reasoning="x" * 100), Delta(text="never"), Final("stop")]
    llm, _ = _llm(script, stream_redundancy=True, thinking_budget_chars=50)
    with pytest.raises(LLMResponseException):
        llm.ask("q")


def test_repeated_paragraph_is_cut_and_marked():
    paragraph = "The quick brown fox jumps over the lazy dog while the band plays on. " * 4
    llm, _ = _llm(text_script(paragraph, "\n\n" + paragraph, "\n\nnever"), stream_redundancy=True)
    result = llm.ask("q")
    assert result.truncated and result.truncation_reason == "repeated_paragraph"
    assert result.response == paragraph.strip()


# -- JSON -------------------------------------------------------------------

def test_json_value_is_extracted():
    llm, backend = _llm(text_script('```json\n{"Search Query": ', '"bach organ"}\n```'))
    assert llm.generate_json_get_value("q", "search_query").response == "bach organ"
    request = backend.calls[0]["req"]
    assert request.json_mode and request.reasoning_effort == "none"


def test_ask_with_json_key_returns_the_value():
    llm, _ = _llm(text_script('{"scores": {"0": 0.5}}'))
    assert llm.ask("q", json_key="scores").response == {"0": 0.5}


def test_json_answer_in_cjk_is_kept():
    llm, _ = _llm(text_script('{"q": "久石譲の音楽を探してください"}'))
    assert llm.generate_json_get_value("q", "q").response == "久石譲の音楽を探してください"


@pytest.mark.parametrize("answer", ["no json here", '{"other": 1}'])
def test_missing_json_value_gives_none(answer):
    llm, _ = _llm(text_script(answer))
    assert llm.generate_json_get_value("q", "genre") is None


def test_json_ignores_the_redundancy_settings():
    script = [Delta(reasoning="x" * 100), Delta(text='{"genre": "jazz"}'), Final("stop")]
    llm, _ = _llm(script, stream_redundancy=True, thinking_budget_chars=5)
    assert llm.generate_json_get_value("q", "genre").response == "jazz"


# -- Skipping ---------------------------------------------------------------

def test_skip_returns_none_while_the_server_has_not_answered():
    release = threading.Event()
    llm, backend = _llm(
        text_script("late"), run_context=_always_skip(), on_event=lambda: release.wait(10)
    )
    try:
        started = time.monotonic()
        assert llm.ask("q") is None
        assert time.monotonic() - started < 5
    finally:
        release.set()
    assert llm.get_failure_count() == 0


def test_skip_during_the_stream_stops_the_generation():
    skipped = threading.Event()
    seen = []

    def on_event():
        seen.append(1)
        if len(seen) == 2:
            skipped.set()
            # Leaves the adapter time to notice the skip and cancel.
            time.sleep(LLM.CHECK_INTERVAL * 5)

    llm, backend = _llm(
        text_script("a", "b", "c", "d"), run_context=_skip_when(skipped), on_event=on_event
    )
    assert llm.ask("q") is None
    deadline = time.monotonic() + 5
    while not (backend.closed and backend.closed[0]["value"]) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert backend.closed[0]["value"]
    assert len(seen) < 5


def test_skip_is_ignored_when_not_interruptible():
    llm, _ = _llm(text_script("complete"), run_context=_always_skip())
    assert llm.ask("q", interrupt_on_skip=False).response == "complete"


# -- Priority ---------------------------------------------------------------

@pytest.mark.parametrize("state_key, expected", [("muse", 0), ("extension_manager", 1), ("track_affinity", 1)])
def test_dj_text_goes_before_scoring(state_key, expected, monkeypatch):
    llm, _ = _llm(text_script("ok"), state_key=state_key)
    seen = {}
    original = llm._fixed_client.generate

    def generate(request, **kwargs):
        seen.update(kwargs)
        return original(request, **kwargs)

    monkeypatch.setattr(llm._fixed_client, "generate", generate)
    llm.ask("q")
    assert seen["priority"] == expected
