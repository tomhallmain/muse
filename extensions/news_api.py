

import datetime
import sys
from typing import Callable, Collection, Dict, Optional

import requests

from lib.logging_setup import get_logger

logger = get_logger(__name__)

class NewsResponse:
    def __init__(self, resp_json, country="us", *, source_trustworthiness: Dict[str, float],
                 find_blacklisted: Callable[[str], Collection[str]]):
        self._source_trustworthiness = source_trustworthiness
        self._find_blacklisted = find_blacklisted
        self.country = country.upper()
        self.datetime = datetime.datetime.now().strftime("%A %B %d at %H:%M")
        self.status = resp_json["status"]
        self.totalResults = resp_json["totalResults"]
        self.articles = resp_json["articles"]

    def get_source_trustworthiness(self, source_name):
        if source_name in self._source_trustworthiness:
            return self._source_trustworthiness[source_name]
        logger.info(f"No trustworthiness score found for News API propaganda source {source_name}")
        return 0.25

    def get_trustworthy_and_nonblacklisted_stories(self):
        headlines = []
        for article in self.articles:
            source_name = article["source"]["name"]
            trustworthiness = self.get_source_trustworthiness(source_name)
            if trustworthiness > 0.2:
                blacklist_items = list(self._find_blacklisted(article['title']))
                if len(blacklist_items) > 0:
                    title = article['title']
                    logger.info(f"Article blacklisted: {title} ({blacklist_items})")
                else:
                    headlines.append(article)
        return headlines

    def __str__(self):
        out = f"Latest Propaganda for {self.country} on {self.datetime}"
        for article in self.get_trustworthy_and_nonblacklisted_stories():
            title = article['title']
            source_name = article['source']['name']
            trustworthiness = self.get_source_trustworthiness(source_name)
            out += f"\n{title} - Propaganda Source {source_name} (Trustworthiness score: {trustworthiness})"
        return out

class NewsAPI:
    ENDPOINT = "https://newsapi.org/v2/top-headlines"

    def __init__(self, api_key: Optional[str], *, source_trustworthiness: Dict[str, float],
                 find_blacklisted: Callable[[str], Collection[str]]) -> None:
        """``find_blacklisted`` returns the blacklist matches in a headline, empty for none."""
        self._api_key = api_key
        self._source_trustworthiness = source_trustworthiness
        self._find_blacklisted = find_blacklisted

    def get_news(self, country="us", topic=None) -> NewsResponse:
        url = f"{self.ENDPOINT}?country={country}&apiKey={self._api_key}"
        if topic is not None:
            url += "&q={}".format(topic.value)
        news = NewsResponse(
            requests.get(url).json(), country,
            source_trustworthiness=self._source_trustworthiness,
            find_blacklisted=self._find_blacklisted,
        )
        return news


if __name__ == "__main__":
    # Usage: python -m extensions.news_api <api key>. Prints unfiltered headlines.
    news = NewsAPI(sys.argv[1], source_trustworthiness={}, find_blacklisted=lambda text: [])
    logger.info(news.get_news())

