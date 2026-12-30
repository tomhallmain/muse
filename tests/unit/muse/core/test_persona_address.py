"""The persona's form of address reaches every request for spoken text, in the
prompt itself, because the system prompt is left out of most requests."""

from unittest.mock import MagicMock

import pytest

from muse.core.dj_persona import DJPersona
from muse.core.muse import Muse
from muse.core.prompter import Prompter
from muse.integrations.llm_adapter import LLMResult
from lib.translations import SUPPORTED_LANGUAGE_CODES

_WITH_FORMS = [code for code in SUPPORTED_LANGUAGE_CODES if code != "en"]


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


def _use_persona(muse, **overrides):
    values = dict(
        name="Test DJ", voice_name="test_voice", s="M", tone="friendly",
        characteristics=["energetic"], system_prompt="PERSONA TEXT",
        language="German", language_code="de", is_mock=True,
    )
    values.update(overrides)
    persona = DJPersona(**values)
    muse.memory.get_persona_manager().current_persona = persona
    return persona


@pytest.mark.unit
class TestAddressFiles:
    @pytest.mark.parametrize("language_code", _WITH_FORMS)
    def test_formal_and_informal_differ(self, language_code):
        prompter = Prompter()
        formal = prompter.get_address_prompt("formal", language_code)
        informal = prompter.get_address_prompt("informal", language_code)
        assert formal and informal and formal != informal

    def test_english_has_none(self):
        assert Prompter().get_address_prompt("formal", "en") == ""


@pytest.mark.unit
class TestAddressInRequests:
    @pytest.mark.parametrize("address", ["formal", "informal"])
    def test_topic_request(self, muse, address):
        _use_persona(muse, address=address)
        muse.generate_text("TOPIC")
        prompt = muse.llm.ask.call_args.args[0]
        assert prompt.startswith("TOPIC")
        assert prompt.endswith(Prompter().get_address_prompt(address, "de"))

    def test_without_time_context(self, muse):
        _use_persona(muse)
        muse.generate_text("TOPIC", include_time_context=False)
        expected = "TOPIC\n" + Prompter().get_address_prompt("formal", "de")
        assert muse.llm.ask.call_args.args[0] == expected

    def test_english_prompt_is_unchanged(self, muse):
        _use_persona(muse, language="English", language_code="en")
        muse.generate_text("TOPIC", include_time_context=False)
        assert muse.llm.ask.call_args.args[0] == "TOPIC"

    def test_json_request_has_none(self, muse):
        _use_persona(muse)
        muse.generate_text("TOPIC", json_key="prompt", include_time_context=False)
        assert muse.llm.ask.call_args.args[0] == "TOPIC"

    def test_introduction(self, muse):
        persona = _use_persona(muse, address="informal")
        muse._do_introduction(persona)
        prompt = muse.llm.ask.call_args.args[0]
        assert prompt.endswith(Prompter().get_address_prompt("informal", "de"))
