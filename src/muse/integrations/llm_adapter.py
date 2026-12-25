"""Muse's interface to the LLM package.

LLM adds what is specific to Muse to extensions.llm: skipping, priorities,
the occasional system prompt, and rejection of text the TTS model cannot
speak.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
import threading
from typing import Any, List, Optional

from extensions.llm import (
    PRIORITY_BACKGROUND,
    PRIORITY_INTERACTIVE,
    CancelToken,
    DefaultRedundancyPolicy,
    GenerationRequest,
    GenerationResult,
    LLMClient,
    LLMGenerationCancelled,
    LLMResponseException,
    LLMUnavailable,
    Message,
    RedundancyPolicy,
    get_json_value,
)
from extensions.llm.client import FAILURE_THRESHOLD
from muse.utils.llm_config import PURPOSE_MUSE, get_llm_client
from lib.logging_setup import get_logger
from lib.translations import I18N
from lib.utils import Utils

_ = I18N._

logger = get_logger(__name__)

# Text some models append when they imitate an interrupted chat.
_CUT_OFF_NOTE = (
    "---\n\n**Note:** The assistant's response is cut off due to the user "
    "stopping the interaction.\n\n---"
)
_MAX_CJK_PERCENT = 50


@dataclass
class LLMResult:
    """*response* is the generated text, or the extracted value of a JSON
    request."""

    response: Any
    truncated: bool = False
    truncation_reason: str = ""


def speakable_text(text: str) -> str:
    """*text* without the cut-off note, or "" if it is mostly CJK
    characters, which the Coqui TTS model does not support."""
    if Utils.get_cjk_character_ratio(text, _MAX_CJK_PERCENT):
        return ""
    if _CUT_OFF_NOTE not in text:
        return text
    if Utils.get_cjk_character_ratio(text[:text.find(_CUT_OFF_NOTE)].strip(), _MAX_CJK_PERCENT):
        return ""
    return text.replace(_CUT_OFF_NOTE, "").strip()


class LLM:
    """LLM access for one purpose (see muse.utils.llm_config.PURPOSES).

    The client is looked up for each request, so changed settings apply to
    the next one.
    """

    DEFAULT_SYSTEM_PROMPT_DROP_RATE = 0.9  # 90% chance to drop system prompt
    CHECK_INTERVAL = 0.1  # Seconds between checks for a skip

    def __init__(self, state_key: str, run_context=None, config_obj=None, client: Optional[LLMClient] = None):
        """*client* replaces the shared client for *state_key*."""
        self.state_key = state_key
        self.run_context = run_context
        self._config_obj = config_obj
        self._fixed_client = client

    @classmethod
    def from_config(cls, config_obj=None, *, state_key: str, run_context=None) -> "LLM":
        return cls(state_key, run_context=run_context, config_obj=config_obj)

    def _client(self) -> LLMClient:
        if self._fixed_client is not None:
            return self._fixed_client
        return get_llm_client(self.state_key, self._config_obj)

    # -- Failure state ------------------------------------------------------

    def get_failure_count(self) -> int:
        """Failures in a row. An invalid configuration counts as failing."""
        try:
            return self._client().failure_count()
        except LLMUnavailable:
            return FAILURE_THRESHOLD

    def is_failing(self) -> bool:
        """True while requests are refused after repeated failures. This ends
        after a pause, when one request is let through to test the server."""
        try:
            return self._client().is_failing()
        except LLMUnavailable:
            return True

    def get_llm_penalty(self) -> float:
        """Factor from 1.0 downwards that shrinks with the failure count."""
        return 1.0 / (1.0 + math.log2(1.0 + self.get_failure_count()))

    # -- Requests -----------------------------------------------------------

    def ask(
        self,
        query: str,
        json_key: Optional[str] = None,
        timeout: Optional[float] = None,
        system_prompt: Optional[str] = None,
        system_prompt_drop_rate: float = DEFAULT_SYSTEM_PROMPT_DROP_RATE,
        interrupt_on_skip: bool = True,
    ) -> Optional[LLMResult]:
        """Generate text to be spoken, or with *json_key* a JSON value.

        Returns None if a skip stopped the generation, and raises
        LLMResponseException if it failed or gave no usable text. With
        *interrupt_on_skip* False the generation runs to completion, for
        content that should be delivered complete or not at all; the caller
        then decides whether the result is still wanted.
        """
        if json_key is not None:
            return self.generate_json_get_value(
                query,
                json_key,
                timeout=timeout,
                system_prompt=system_prompt,
                system_prompt_drop_rate=system_prompt_drop_rate,
                interrupt_on_skip=interrupt_on_skip,
            )
        client = self._client()
        request = GenerationRequest(
            self._messages(query, system_prompt, system_prompt_drop_rate),
            # Always streamed: a buffered request cannot be stopped before
            # its whole response is generated.
            stream=True,
            timeout=timeout or client.settings.timeout_seconds,
        )
        result = self._run(client, request, self._redundancy_policy(client), interrupt_on_skip)
        if result is None:
            return None
        text = speakable_text(result.text)
        if not text.strip():
            raise LLMResponseException(_("The LLM response contains no usable text"))
        return LLMResult(text, result.truncated, result.truncation_reason)

    def generate_json_get_value(
        self,
        query: str,
        json_key: str,
        timeout: Optional[float] = None,
        system_prompt: Optional[str] = None,
        system_prompt_drop_rate: float = DEFAULT_SYSTEM_PROMPT_DROP_RATE,
        interrupt_on_skip: bool = True,
    ) -> Optional[LLMResult]:
        """Ask for a JSON object and return the value of *json_key*.

        Returns None if a skip stopped the generation or the response has no
        such value, and raises LLMResponseException if the generation failed.
        """
        client = self._client()
        request = GenerationRequest(
            self._messages(query, system_prompt, system_prompt_drop_rate),
            json_mode=True,
            stream=True,
            timeout=timeout or client.settings.timeout_seconds,
            # These answers are short and structured; reasoning only delays them.
            reasoning_effort="none",
        )
        # No redundancy policy: a stopped stream would leave partial JSON.
        result = self._run(client, request, None, interrupt_on_skip)
        if result is None:
            return None
        if result.is_empty():
            raise LLMResponseException(_("The LLM response contains no usable text"))
        try:
            return LLMResult(get_json_value(result.text, json_key))
        except LLMResponseException as e:
            logger.error(_("Failed to read \"{0}\" from the LLM response: {1}").format(json_key, e))
            return None

    @staticmethod
    def _messages(query: str, system_prompt: Optional[str], drop_rate: float) -> List[Message]:
        messages = [Message.user(query)]
        if system_prompt and random.random() >= drop_rate:
            messages.insert(0, Message.system(system_prompt))
        return messages

    @staticmethod
    def _redundancy_policy(client: LLMClient) -> Optional[RedundancyPolicy]:
        if not client.settings.stream_redundancy:
            return None
        # Passed explicitly because the client's own policy replaces an unset
        # budget with a default, while a blank setting means no limit.
        return DefaultRedundancyPolicy(thinking_budget_chars=client.settings.thinking_budget_chars)

    def _run(
        self,
        client: LLMClient,
        request: GenerationRequest,
        policy: Optional[RedundancyPolicy],
        interrupt_on_skip: bool,
    ) -> Optional[GenerationResult]:
        """Run *request* on a worker thread; None if a skip stopped it.

        The thread lets a skip return at once: until the server starts its
        response there is nothing the token could close.
        """
        cancel = CancelToken()
        results: List[GenerationResult] = []
        errors: List[Exception] = []
        priority = PRIORITY_INTERACTIVE if self.state_key == PURPOSE_MUSE else PRIORITY_BACKGROUND

        def generate() -> None:
            try:
                results.append(client.generate(
                    request, cancel=cancel, priority=priority, redundancy_policy=policy,
                ))
            except Exception as e:
                errors.append(e)

        logger.info(f"Asking LLM {client.settings.model or '(server default)'} "
                    f"({self.state_key}):\n{request.messages[-1].text}")
        thread = threading.Thread(target=generate, name=f"llm-{self.state_key}", daemon=True)
        thread.start()
        while thread.is_alive():
            if interrupt_on_skip and self.run_context is not None and self.run_context.should_skip():
                logger.info("Cancelling LLM generation due to skip request")
                cancel.cancel()
                return None
            thread.join(self.CHECK_INTERVAL)

        if errors:
            error = errors[0]
            if isinstance(error, LLMGenerationCancelled):
                return None
            if isinstance(error, LLMResponseException):
                raise error
            raise LLMResponseException(_("LLM generation failed: {0}").format(error)) from error
        return results[0]
