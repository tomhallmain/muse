"""Blacklist review: asks the LLM whether matches in a text are false positives.

The answer decides only about the text it was asked for. What the LLM considers
harmless goes to muse.library_data.blacklist_review_store as a suggested
exclusion pattern, which the user approves or rejects.
"""

from __future__ import annotations

import json
import re
from typing import Iterable, Optional

from lib.logging_setup import get_logger
from lib.translations import I18N
from lib.utils import Utils
from muse.core.prompter import Prompter
from muse.integrations.llm_adapter import LLM
from muse.library_data.blacklist import Blacklist, BlacklistMatch
from muse.library_data.blacklist_review_store import (
    ReviewedExclusion,
    BlacklistReviewStore,
    ReviewStatus,
    compile_exclusion,
    patterns_by_string,
)

_ = I18N._

logger = get_logger(__name__)

# The language the blacklist is written for, where its matches stand as they are.
BLACKLIST_LANGUAGE = "en"
# A text with more matches than this is generated again without a review.
MAX_REVIEWED_MATCHES = 20
REVIEW_TIMEOUT_SECONDS = 60
_MAX_PATTERN_LENGTH = 120
# Limits how many ways a pattern can try to match, and so its running time.
_MAX_PATTERN_CHOICES = 12


def find_violations_after_review(
    llm: LLM,
    text: str,
    language_code: str,
    ignored_tags: Iterable[str] = (),
    interrupt_on_skip: bool = True,
) -> dict:
    """Blacklist matches in *text*, as find_blacklisted_items() returns them,
    without the wording that is excluded for the language or that the LLM
    considers harmless here."""
    ignored = set(ignored_tags)

    def violations(exclusions) -> dict:
        found = Blacklist.find_blacklisted_items(text, reviewed_exclusions=exclusions)
        return {tag: string for tag, string in found.items() if tag not in ignored}

    approved = BlacklistReviewStore.patterns_for(language_code)
    found = violations(approved)
    if not found or language_code == BLACKLIST_LANGUAGE:
        return found

    matches = Blacklist.find_matches(text, approved, ignored)
    rejected = BlacklistReviewStore.patterns_for(language_code, ReviewStatus.REJECTED)
    if len(matches) > MAX_REVIEWED_MATCHES or any(
        _covers(pattern, match.text, match.start)
        for match in matches for pattern in rejected.get(match.item.string, ())
    ):
        return found

    suggestions = suggest_exclusions(llm, matches, language_code, interrupt_on_skip)
    if not suggestions:
        return found
    BlacklistReviewStore.record(suggestions)
    combined = {string: list(patterns) for string, patterns in approved.items()}
    for string, patterns in patterns_by_string(suggestions).items():
        combined.setdefault(string, []).extend(patterns)
    remaining = violations(combined)
    summary = "\n".join(
        f'  "{s.blacklist_string}" → {s.pattern} ("{s.example}")' for s in suggestions)
    if remaining:
        logger.info(_("The LLM considers some blacklist matches harmless ({0}), suggested exclusions:").format(
            language_code) + "\n" + summary)
    else:
        logger.info(_("Blacklist bypassed for this text ({0}), suggested exclusions:").format(
            language_code) + "\n" + summary)
    return remaining


def suggest_exclusions(
    llm: LLM,
    matches: list[BlacklistMatch],
    language_code: str,
    interrupt_on_skip: bool = True,
) -> list[ReviewedExclusion]:
    """An exclusion for each match the LLM considers harmless. Never raises;
    without a usable answer the list is empty and the matches stand."""
    try:
        prompt = Prompter().get_prompt("review_blacklist_matches")
        prompt = prompt.replace("LANGUAGE", Utils.get_english_language_name(language_code))
        prompt = prompt.replace("MATCHES", "\n".join(
            f"{i}: " + json.dumps(
                {"pattern": match.item.string, "word": match.word, "context": match.context()},
                ensure_ascii=False)
            for i, match in enumerate(matches)
        ))
        result = llm.generate_json_get_value(
            prompt, "reviews", timeout=REVIEW_TIMEOUT_SECONDS, interrupt_on_skip=interrupt_on_skip)
    except Exception as e:
        logger.warning(_("Blacklist matches could not be reviewed: {0}").format(e))
        return []
    if result is None:
        return []
    if not isinstance(result.response, dict):
        logger.warning(_("The review of the blacklist matches returned an unusable response"))
        return []

    suggestions = {}
    for i, match in enumerate(matches):
        review = result.response.get(str(i))
        if not isinstance(review, dict) or review.get("harmless") is not True:
            continue
        pattern = _usable_pattern(review.get("exclusion"), match)
        if pattern is None:
            logger.info(f"No usable exclusion for \"{match.word}\" (blacklist item \"{match.item.string}\")")
            continue
        suggestion = ReviewedExclusion(
            match.item.string, language_code, pattern, example=match.context())
        suggestions.setdefault(suggestion.key, suggestion)
    return list(suggestions.values())


def _usable_pattern(suggested: object, match: BlacklistMatch) -> Optional[str]:
    """The LLM's pattern if it is narrow enough, otherwise one for the literal
    word, or for the word and the next one."""
    begin, end = match.word_span
    # "\b" written with one backslash in the JSON answer arrives as a backspace.
    candidates = [suggested.replace("\b", r"\b")] if isinstance(suggested, str) else []
    candidates.append(rf"\b{re.escape(match.text[begin:end])}\b")
    next_word = re.match(r"[ \t]+\w+", match.text[end:])
    if next_word:
        candidates.append(rf"\b{re.escape(match.text[begin:end + next_word.end()])}\b")
    return next((c for c in candidates if is_narrow_exclusion(c, match)), None)


def is_narrow_exclusion(pattern: str, match: BlacklistMatch) -> bool:
    """Whether *pattern* covers whole words at *match* and leaves the wording
    the blacklist item is for blocked."""
    if not pattern or len(pattern) > _MAX_PATTERN_LENGTH or _has_wildcard(pattern):
        return False
    try:
        compiled = compile_exclusion(pattern)
    except re.error:
        return False
    return (
        _covers(compiled, match.text, match.start, whole_words=True)
        and not _covers(compiled, match.bare_text, 0)
    )


def _has_wildcard(pattern: str) -> bool:
    if any(char.isalnum() and char not in "bs" for char in re.findall(r"\\(.)", pattern, re.DOTALL)):
        return True
    unescaped = re.sub(r"\\.", "", pattern, flags=re.DOTALL)
    return (
        re.search(r"[.*+{]|\[\^", unescaped) is not None
        or sum(unescaped.count(char) for char in "?|") > _MAX_PATTERN_CHOICES
    )


def _covers(pattern: re.Pattern, text: str, position: int, whole_words: bool = False) -> bool:
    for found in pattern.finditer(text):
        begin, end = found.span()
        if begin <= position < end:
            return not whole_words or not (_splits_word(text, begin) or _splits_word(text, end))
    return False


def _splits_word(text: str, index: int) -> bool:
    return re.match(r"\w\w", text[index - 1:index + 1]) is not None if index > 0 else False
