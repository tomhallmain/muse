"""The DJ introduction is one LLM request that carries the persona as its
system prompt, and the time since the last sign-off reaches the prompt."""

import time
from unittest.mock import MagicMock

import pytest

from extensions.llm import LLMResponseException
from muse.integrations.llm_adapter import LLMResult
from muse.core.dj_persona import DJPersona
from muse.core.muse import Muse
from muse.core.prompter import Prompter
from lib.translations import I18N

_ = I18N._

_HOUR = 3600


def _persona(**overrides):
    values = dict(
        name="Test DJ", voice_name="test_voice", s="M", tone="friendly",
        characteristics=["energetic"], system_prompt="PERSONA TEXT", is_mock=True,
    )
    values.update(overrides)
    return DJPersona(**values)


@pytest.fixture
def muse(mock_args, mock_data_callbacks):
    from muse.core.run_context import RunContext

    mock_args.muse = True
    instance = Muse(args=mock_args, library_data=mock_data_callbacks,
                    run_context=RunContext(), ui_callbacks=None)
    instance.llm = MagicMock()
    instance.llm.ask.return_value = LLMResult("Good evening.")
    instance.prepare_to_say = MagicMock()
    return instance


@pytest.mark.unit
class TestIntroductionRequest:
    def test_one_request_with_the_persona_always_included(self, muse):
        persona = _persona()
        muse.memory.get_persona_manager().current_persona = persona

        muse._do_introduction(persona)

        muse.llm.ask.assert_called_once()
        kwargs = muse.llm.ask.call_args.kwargs
        assert "PERSONA TEXT" in kwargs["system_prompt"]
        assert kwargs["system_prompt_drop_rate"] == 0
        assert muse.prepare_to_say.call_args.args[0] == "Good evening."
        assert persona.last_hello_time and persona.last_signoff_time

    def test_reintroduction_names_the_time_since_the_last_signoff(self, muse):
        now = time.time()
        persona = _persona(last_hello_time=now - 5 * _HOUR, last_signoff_time=now - 3 * _HOUR)
        # Fixed, since the real choice also depends on the time of day.
        from muse.utils.globals import IntroType
        muse._determine_intro_type = lambda _now, _persona: IntroType.REINTRO
        expected = persona.get_last_tuned_in_str()

        muse._do_introduction(persona)

        assert expected in muse.llm.ask.call_args.args[0]

    def test_no_request_when_no_introduction_is_due(self, muse):
        now = time.time()
        muse._do_introduction(_persona(last_hello_time=now, last_signoff_time=now))
        muse.llm.ask.assert_not_called()
        muse.prepare_to_say.assert_not_called()

    def test_failure_falls_back_to_a_short_greeting(self, muse):
        muse.llm.ask.side_effect = LLMResponseException("down")
        muse._do_introduction(_persona())
        assert muse.prepare_to_say.call_args.args[0] == _("Hello, I'm your DJ")


@pytest.mark.unit
class TestStoredContextIsIgnored:
    def test_in_config(self):
        data = _persona().to_dict()
        assert "context" not in data
        assert not hasattr(DJPersona.from_dict({**data, "context": [1, 2]}), "context")

    def test_in_a_pickle(self):
        persona = DJPersona.__new__(DJPersona)
        persona.__setstate__({**_persona().__dict__, "context": [1, 2]})
        assert "context" not in persona.__dict__


@pytest.mark.unit
@pytest.mark.parametrize("language_code", ["de", "en", "es", "fr", "it", "pt", "ru"])
def test_persona_prompt_formats(language_code):
    text = Prompter().get_persona_initialization_prompt(language_code).format(
        name="N", sex="s", tone="t", characteristics="c", system_prompt="PERSONA TEXT",
        time="t", day="d", date="d", language_code=language_code, language_name="l",
    )
    assert "PERSONA TEXT" in text
