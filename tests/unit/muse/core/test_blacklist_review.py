"""False positives of the blacklist: the LLM's review of matches, the narrowness
rules for its patterns, and the stored exclusions."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from extensions.llm import LLMResponseException
from muse.core.blacklist_review import find_violations_after_review, is_narrow_exclusion
from muse.library_data.blacklist import Blacklist, BlacklistItem
from muse.library_data.blacklist_review_store import (
    ReviewedExclusion,
    BlacklistReviewStore,
    ReviewStatus,
)

THICKEST = "Holen Sie Ihre dickste Jacke hervor"


@pytest.fixture(autouse=True)
def _blacklist():
    Blacklist.set_blacklist([
        BlacklistItem("dick"),
        BlacklistItem("spit"),
        BlacklistItem("j(ac|er|or)k*(off|it)", use_regex=True),
        BlacklistItem("(s|x|z)ex", use_regex=True, use_word_boundary=False),
    ])


def _llm(*reviews):
    """An LLM answering with (harmless, exclusion) for each match in order."""
    llm = MagicMock()
    llm.generate_json_get_value.return_value = SimpleNamespace(response={
        str(i): {"harmless": harmless, "exclusion": exclusion}
        for i, (harmless, exclusion) in enumerate(reviews)
    })
    return llm


def _match(text, index=0):
    return Blacklist.find_matches(text)[index]


@pytest.mark.unit
class TestMatches:
    def test_every_item_in_a_tag_is_found_once(self):
        matches = Blacklist.find_matches("Der dicke Spitzenreiter, und mehr. Ende")
        assert [(m.item.string, m.word) for m in matches] == [("dick", "dicke"), ("spit", "Spitzenreiter")]

    def test_bare_text_is_the_blocked_wording(self):
        assert _match(THICKEST).bare_text == "dick"
        assert _match("der Flussexport").bare_text == "sex"

    def test_exclusion_leaves_another_match_in_the_same_tag(self):
        BlacklistReviewStore.record([ReviewedExclusion("dick", "de", r"\bdickste\b", ReviewStatus.APPROVED)])
        exclusions = BlacklistReviewStore.patterns_for("de")
        assert not Blacklist.find_blacklisted_items(THICKEST, reviewed_exclusions=exclusions)
        assert Blacklist.find_blacklisted_items(THICKEST + " dick pic", reviewed_exclusions=exclusions)


@pytest.mark.unit
class TestNarrowness:
    @pytest.mark.parametrize("text, pattern", [
        (THICKEST, r"\bdick(e|er|ste)\b"),
        ("wenn Sie dick genug angezogen sind", r"\bdick genug\b"),
        ("der Flussexport", r"\bFlussexport\b"),
        ("warme Jacke und niemand will um Mitternacht frieren", r"\bJacke\b"),
    ])
    def test_accepted(self, text, pattern):
        assert is_narrow_exclusion(pattern, _match(text))

    @pytest.mark.parametrize("pattern", [
        r"\bdick\w*\b", r"dick.*", r"dick", r"\bdick(ste)?\b", r"\bJacke\b", r"(", "", r"dickst", r"\bdick[^x]te\b",
    ])
    def test_refused(self, pattern):
        assert not is_narrow_exclusion(pattern, _match(THICKEST))

    def test_pattern_for_the_blocked_wording_across_words(self):
        assert not is_narrow_exclusion(r"\bjack\b", _match("jack off"))


@pytest.mark.unit
class TestReview:
    def test_harmless_match_is_bypassed_and_stored(self):
        assert find_violations_after_review(_llm((True, r"\bdickste\b")), THICKEST, "de") == {}
        stored = BlacklistReviewStore.get_all()
        assert [(e.key, e.status) for e in stored] == [
            (("dick", "de", r"\bdickste\b"), ReviewStatus.SUGGESTED)]

    def test_suggestion_has_no_effect_on_the_next_text(self):
        find_violations_after_review(_llm((True, r"\bdickste\b")), THICKEST, "de")
        assert find_violations_after_review(_llm((False, None)), THICKEST, "de")

    def test_approved_exclusion_needs_no_review(self):
        find_violations_after_review(_llm((True, r"\bdickste\b")), THICKEST, "de")
        BlacklistReviewStore.update(("dick", "de", r"\bdickste\b"), status=ReviewStatus.APPROVED)
        llm = _llm()
        assert find_violations_after_review(llm, THICKEST, "de") == {}
        llm.generate_json_get_value.assert_not_called()
        assert find_violations_after_review(llm, THICKEST, "en")

    def test_rejected_exclusion_stands_without_review(self):
        BlacklistReviewStore.record([ReviewedExclusion("dick", "de", r"\bdickste\b", ReviewStatus.REJECTED)])
        llm = _llm((True, r"\bdick(ste|er)\b"))
        assert find_violations_after_review(llm, THICKEST, "de")
        llm.generate_json_get_value.assert_not_called()

    def test_one_real_violation_keeps_the_text_blocked(self):
        text = THICKEST + ", dick pic"
        assert find_violations_after_review(_llm((True, r"\bdickste\b"), (False, None)), text, "de").get("dick pic") == "dick"

    @pytest.mark.parametrize("pattern", [r"\bdick\w*", None, "\bdickste\b"])
    def test_unusable_pattern_is_replaced_by_the_literal_word(self, pattern):
        assert find_violations_after_review(_llm((True, pattern)), THICKEST, "de") == {}
        assert BlacklistReviewStore.get_all()[0].pattern == r"\bdickste\b"

    @pytest.mark.parametrize("response", [None, SimpleNamespace(response=["x"]), SimpleNamespace(response={"0": True})])
    def test_unusable_answer_keeps_the_violation(self, response):
        llm = MagicMock()
        llm.generate_json_get_value.return_value = response
        assert find_violations_after_review(llm, THICKEST, "de")

    def test_failed_request_keeps_the_violation(self):
        llm = MagicMock()
        llm.generate_json_get_value.side_effect = LLMResponseException("boom")
        assert find_violations_after_review(llm, THICKEST, "de")

    def test_english_is_not_reviewed(self):
        llm = _llm((True, r"\bdickste\b"))
        assert find_violations_after_review(llm, THICKEST, "en")
        llm.generate_json_get_value.assert_not_called()

    def test_ignored_tags_are_not_reviewed(self):
        llm = _llm()
        assert find_violations_after_review(llm, THICKEST, "de", ignored_tags=[THICKEST]) == {}
        llm.generate_json_get_value.assert_not_called()


@pytest.mark.unit
class TestStore:
    def test_repeated_suggestion_is_counted_and_keeps_its_status(self):
        exclusion = ReviewedExclusion("dick", "de", r"\bdickste\b")
        BlacklistReviewStore.record([exclusion])
        BlacklistReviewStore.update(exclusion.key, status=ReviewStatus.REJECTED)
        BlacklistReviewStore.record([exclusion])
        stored = BlacklistReviewStore.get_all()
        assert [(e.count, e.status) for e in stored] == [(2, ReviewStatus.REJECTED)]

    def test_edit_to_an_existing_pattern_merges(self):
        first = ReviewedExclusion("dick", "de", r"\bdickste\b")
        second = ReviewedExclusion("dick", "de", r"\bdicke\b")
        BlacklistReviewStore.record([first, second])
        BlacklistReviewStore.update(first.key, pattern=second.pattern)
        assert [e.key for e in BlacklistReviewStore.get_all()] == [second.key]
