"""Results of the blacklist review: exclusion patterns per language.

The blacklist is mostly English, so its items match unrelated words of other
languages. muse.core.blacklist_review has the LLM judge such matches and records
a pattern for each harmless one here; the user then decides about it in
muse.ui.blacklist_review_window. A suggestion has no effect until it is approved.
An approved pattern applies to texts in its language, next to the item's own
exception_pattern; wording under a rejected one always counts as a violation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import datetime
from enum import Enum
from functools import lru_cache
import re
import threading
from typing import Iterable, Optional

from lib.logging_setup import get_logger
from lib.translations import I18N
from muse.utils.app_info_cache import app_info_cache

_ = I18N._

logger = get_logger(__name__)


class ReviewStatus(Enum):
    SUGGESTED = "suggested"
    APPROVED = "approved"
    REJECTED = "rejected"

    def display(self) -> str:
        return {
            ReviewStatus.SUGGESTED: _("Suggested"),
            ReviewStatus.APPROVED: _("Approved"),
            ReviewStatus.REJECTED: _("Rejected"),
        }[self]


@lru_cache(maxsize=1024)
def compile_exclusion(pattern: str) -> re.Pattern:
    """Raises re.error for an invalid pattern."""
    return re.compile(pattern, re.IGNORECASE)


@dataclass(frozen=True)
class ReviewedExclusion:
    """*pattern* covers harmless wording that the blacklist item *blacklist_string* matches."""

    blacklist_string: str
    language: str
    pattern: str
    status: ReviewStatus = ReviewStatus.SUGGESTED
    example: str = ""
    count: int = 1
    last_seen: str = ""

    @property
    def key(self) -> tuple[str, str, str]:
        return self.blacklist_string, self.language, self.pattern

    def to_dict(self) -> dict:
        return {**asdict(self), "status": self.status.value}

    @classmethod
    def from_dict(cls, data: dict) -> Optional["ReviewedExclusion"]:
        """None if the data is unusable."""
        try:
            compile_exclusion(data["pattern"])
            return cls(
                blacklist_string=str(data["blacklist_string"]),
                language=str(data["language"]),
                pattern=data["pattern"],
                status=ReviewStatus(data["status"]),
                example=str(data.get("example", "")),
                count=int(data.get("count", 1)),
                last_seen=str(data.get("last_seen", "")),
            )
        except (KeyError, TypeError, ValueError, re.error) as e:
            logger.warning(_("Ignoring an invalid blacklist exclusion: {0}").format(e))
            return None


class BlacklistReviewStore:
    """The exclusions with their review status. DJ text is generated off the UI thread, so each
    change reads and writes the list under a lock."""

    CACHE_KEY = "blacklist_exclusions"
    _lock = threading.RLock()

    @staticmethod
    def get_all() -> list[ReviewedExclusion]:
        with BlacklistReviewStore._lock:
            stored = app_info_cache.get(BlacklistReviewStore.CACHE_KEY, default_val=[])
            return [e for e in map(ReviewedExclusion.from_dict, stored) if e is not None]

    @staticmethod
    def _save(exclusions: Iterable[ReviewedExclusion]) -> None:
        app_info_cache.set(BlacklistReviewStore.CACHE_KEY, [e.to_dict() for e in exclusions])

    @staticmethod
    def record(exclusions: Iterable[ReviewedExclusion]) -> None:
        """Add new suggestions. A known one is counted again and keeps its status."""
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        with BlacklistReviewStore._lock:
            stored = {e.key: e for e in BlacklistReviewStore.get_all()}
            for exclusion in exclusions:
                known = stored.get(exclusion.key)
                stored[exclusion.key] = (
                    replace(exclusion, last_seen=now) if known is None
                    else replace(known, example=exclusion.example, count=known.count + 1, last_seen=now)
                )
            BlacklistReviewStore._save(stored.values())

    @staticmethod
    def update(key: tuple[str, str, str], **changes) -> None:
        """Change fields of the exclusion with *key*, replacing any other
        exclusion that then has the same key. Raises re.error for an invalid
        pattern."""
        if "pattern" in changes:
            compile_exclusion(changes["pattern"])
        with BlacklistReviewStore._lock:
            exclusions = BlacklistReviewStore.get_all()
            current = next((e for e in exclusions if e.key == key), None)
            if current is None:
                return
            changed = replace(current, **changes)
            BlacklistReviewStore._save(
                changed if e.key == key else e
                for e in exclusions if e.key == key or e.key != changed.key
            )

    @staticmethod
    def remove(key: tuple[str, str, str]) -> None:
        with BlacklistReviewStore._lock:
            BlacklistReviewStore._save(e for e in BlacklistReviewStore.get_all() if e.key != key)

    @staticmethod
    def patterns_for(language: str, status: ReviewStatus = ReviewStatus.APPROVED) -> dict[str, list[re.Pattern]]:
        """Compiled patterns for *language* by blacklist string, as
        Blacklist.find_blacklisted_items() takes them."""
        return patterns_by_string(
            e for e in BlacklistReviewStore.get_all() if e.language == language and e.status == status
        )


def patterns_by_string(exclusions: Iterable[ReviewedExclusion]) -> dict[str, list[re.Pattern]]:
    patterns: dict[str, list[re.Pattern]] = {}
    for exclusion in exclusions:
        patterns.setdefault(exclusion.blacklist_string, []).append(compile_exclusion(exclusion.pattern))
    return patterns
