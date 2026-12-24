"""Content gates shared by every social source: Reddit, Bluesky and Mastodon.

An item is anything carrying these attributes:

    title       the text that may be spoken
    source      the community or instance it came from
    score       an engagement count
    age_hours   how old it is
    sensitive   the platform's own sensitive/NSFW flag
    restricted  quarantined, non-public, or otherwise limited by the platform
    filter_text everything the blacklist should run over

Rejections are whole-item: a social post is one short unit written by a
stranger, so there is no surrounding context to fall back on if part of it is
objectionable.
"""

import datetime
from dataclasses import dataclass
from typing import Callable, Collection, List, Optional

from lib.logging_setup import get_logger
from lib.translations import I18N

_ = I18N._

logger = get_logger(__name__)


@dataclass(frozen=True)
class SocialGates:
    """The thresholds and blacklist lookups a fetched set is filtered by.

    Both lookups return the matches they found, empty for none. They have no
    default, so a source cannot be built without a blacklist by oversight.
    """
    min_score: int
    max_age_hours: float
    min_surviving: int
    max_rejection_ratio: float
    find_blacklisted: Callable[[str], Collection[str]]
    find_blacklisted_source: Callable[[str], Collection[str]]


class SocialSourceUnusable(Exception):
    """Raised when a filtered result set is not fit to speak from.

    Deliberately not a WebConnectionException: that one makes the DJ apologize
    for a network problem out loud, which would be untrue here and would draw
    attention to the filtering. This fails the topic quietly and rotation moves
    on.
    """


def iso_age_hours(timestamp) -> float:
    """Hours since an ISO 8601 timestamp.

    An unreadable or absent one reads as infinitely old, so the age gate drops
    the item rather than letting it through unchecked.
    """
    if not timestamp:
        return float("inf")
    try:
        stamp = datetime.datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
    except ValueError:
        logger.warning(_("Unreadable timestamp: {0}").format(timestamp))
        return float("inf")
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=datetime.timezone.utc)
    now = datetime.datetime.now(datetime.timezone.utc)
    return max(0.0, (now - stamp).total_seconds() / 3600.0)


def source_is_blacklisted(name: str, gates: SocialGates) -> bool:
    """Whether a community or instance name is itself blacklisted."""
    if not name:
        return False
    matches = list(gates.find_blacklisted_source(name))
    if matches:
        logger.info(f"Social source blacklisted: {name} ({matches})")
    return bool(matches)


def _metadata_rejection(item, gates: SocialGates) -> Optional[str]:
    """Why the platform's own metadata disqualifies an item, or None.

    Runs before any text matching: these flags are authoritative and free.
    """
    if item.sensitive:
        return "flagged sensitive"
    if item.restricted:
        return "not public"
    if item.score < gates.min_score:
        return f"score {item.score} below {gates.min_score}"
    if item.age_hours > gates.max_age_hours:
        return f"{item.age_hours:.0f}h old, over {gates.max_age_hours}h"
    if not item.title.strip():
        return "no text"
    return None


def _blacklist_rejection(item, gates: SocialGates) -> Optional[str]:
    tags = list(gates.find_blacklisted(item.filter_text))
    return f"blacklisted: {tags}" if tags else None


def filter_items(items: List, gates: SocialGates) -> List:
    """Items fit to hand to the LLM.

    Raises SocialSourceUnusable when too few survive, or when too large a share
    of the set was rejected. The second condition matters because keyword
    matching catches named subjects rather than themes: a set where a large
    share tripped the blacklist likely holds more items on those themes that
    happen not to name them.
    """
    if not items:
        raise SocialSourceUnusable("No items were returned")

    kept = []
    for item in items:
        reason = _metadata_rejection(item, gates) or _blacklist_rejection(item, gates)
        if reason is None:
            kept.append(item)
        else:
            logger.info(f"Social item rejected ({reason}): {item.title[:80]}")

    rejected = len(items) - len(kept)
    ratio = rejected / len(items)
    logger.info(f"Social filter kept {len(kept)} of {len(items)} items ({ratio:.0%} rejected)")

    if len(kept) < gates.min_surviving:
        raise SocialSourceUnusable(
            f"Only {len(kept)} of {len(items)} items survived filtering, need {gates.min_surviving}"
        )
    if ratio > gates.max_rejection_ratio:
        raise SocialSourceUnusable(
            f"{ratio:.0%} of {len(items)} items were rejected, over the {gates.max_rejection_ratio:.0%} "
            f"limit -- the survivors are a biased remnant"
        )
    return kept


def assemble_payload(header: str, items: List, total: int = -1) -> str:
    """Render the filtered items for the LLM prompt.

    Each item's own __str__ decides what is exposed; nothing here adds fields,
    so authors, URLs and comment text stay out by construction.
    """
    out = header.rstrip() + "\n"
    for counter, item in enumerate(items):
        if total > -1 and counter >= total:
            break
        out += f"{item}\n"
    return out
