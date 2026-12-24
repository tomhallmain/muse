"""The DJ's content clients, set up from the configuration and the blacklist.

Each call builds a new client from the current settings, so a changed setting
applies to the next fetch.
"""

from typing import List, Optional

from extensions.bluesky_api import BlueskyAPI
from extensions.hacker_news_souper import HackerNewsSouper
from extensions.mastodon_api import MastodonAPI
from extensions.news_api import NewsAPI
from extensions.open_weather import OpenWeatherAPI
from extensions.reddit_api import RedditAPI
from extensions.social_filter import SocialGates
from muse.library_data.blacklist import Blacklist
from muse.utils.config import config
from muse.utils.globals import BlacklistItemType


def find_blacklisted_source(name: str) -> dict:
    """Blacklist matches in a community or instance name.

    Checked as a CHANNEL, the type the extension downloader uses for video
    channels, so a name blacklisted once is blacklisted everywhere.
    """
    return Blacklist.find_blacklisted_items(name, item_type=BlacklistItemType.CHANNEL)


def _social_gates(min_score: int, max_age_hours: float) -> SocialGates:
    return SocialGates(
        min_score=min_score,
        max_age_hours=max_age_hours,
        min_surviving=config.social_min_surviving_items,
        max_rejection_ratio=config.social_max_rejection_ratio,
        find_blacklisted=Blacklist.find_blacklisted_items,
        find_blacklisted_source=find_blacklisted_source,
    )


def open_weather_api() -> OpenWeatherAPI:
    return OpenWeatherAPI(config.open_weather_api_key)


def news_api() -> NewsAPI:
    return NewsAPI(
        config.news_api_key,
        source_trustworthiness=config.news_api_source_trustworthiness,
        find_blacklisted=Blacklist.find_blacklisted_items,
    )


def hacker_news() -> HackerNewsSouper:
    return HackerNewsSouper(find_blacklisted=Blacklist.find_blacklisted_items)


def reddit_api(subreddits: Optional[List[str]] = None) -> RedditAPI:
    return RedditAPI(
        subreddits if subreddits is not None else config.reddit_subreddits,
        gates=_social_gates(config.reddit_min_score, config.reddit_max_age_hours),
        client_id=config.reddit_client_id,
        client_secret=config.reddit_client_secret,
    )


def bluesky_api(feeds: Optional[List[str]] = None) -> BlueskyAPI:
    return BlueskyAPI(
        feeds if feeds is not None else config.bluesky_feeds,
        gates=_social_gates(config.bluesky_min_score, config.bluesky_max_age_hours),
        languages=config.bluesky_languages,
        handle=config.bluesky_handle,
        app_password=config.bluesky_app_password,
    )


def mastodon_api(instance: str = "") -> MastodonAPI:
    return MastodonAPI(
        instance or config.mastodon_instance or "",
        gates=_social_gates(config.mastodon_min_score, config.mastodon_max_age_hours),
        languages=config.mastodon_languages,
    )
