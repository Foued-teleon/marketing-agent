"""Concrete research sources: Brave Search API, RSS/Atom, Hacker News (Algolia), Reddit (official OAuth API)."""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import feedparser

from ...config import Competitor
from .base import RawItem, http_client


def _parse_dt(v) -> datetime | None:
    d = _parse_dt_raw(v)
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d  # naive = UTC


def _parse_dt_raw(v) -> datetime | None:
    if not v:
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc)
    if isinstance(v, time.struct_time):
        return datetime(*v[:6], tzinfo=timezone.utc)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        try:
            return parsedate_to_datetime(str(v))
        except (TypeError, ValueError):
            return None


class BraveSource:
    """Brave Search API (web + news). LinkedIn coverage = `site:linkedin.com/posts` queries."""
    key = "brave"
    URL = "https://api.search.brave.com/res/v1/web/search"

    def __init__(self, keywords: list[str], linkedin_keywords: list[str], competitors: list[Competitor],
                 limit: int):
        self.queries: list[tuple[str, str | None]] = [(k, None) for k in keywords]
        self.queries += [(f"site:linkedin.com/posts {k}", None) for k in linkedin_keywords]
        for c in competitors:
            if c.linkedin_slug:
                self.queries.append((f"site:linkedin.com/posts {c.linkedin_slug}", c.name))
            for d in c.domains:
                self.queries.append((f"site:{d}", c.name))
        self.limit = limit

    def available(self) -> bool:
        return bool(os.getenv("BRAVE_API_KEY"))

    def fetch(self, since: datetime) -> list[RawItem]:
        days = max(1, (datetime.now(timezone.utc) - since).days)
        freshness = "pd" if days <= 1 else "pw" if days <= 7 else "pm"
        out: list[RawItem] = []
        with http_client() as c:
            for q, competitor in self.queries:
                r = c.get(self.URL, params={"q": q, "count": min(self.limit, 20), "freshness": freshness},
                          headers={"X-Subscription-Token": os.environ["BRAVE_API_KEY"],
                                   "Accept": "application/json"})
                if r.status_code == 429:
                    time.sleep(1.5)  # free tier: 1 req/s
                    continue
                r.raise_for_status()
                for res in r.json().get("web", {}).get("results", []):
                    src = "linkedin" if "linkedin.com" in res.get("url", "") else "web"
                    out.append(RawItem(src, res["url"], res.get("title", ""), res.get("description", ""),
                                       _parse_dt(res.get("page_age")), competitor))
                time.sleep(1.1)
        return out


class RSSSource:
    key = "rss"

    def __init__(self, feeds: list[str], competitors: list[Competitor], limit: int):
        self.feeds = [(f, None) for f in feeds] + [(f, c.name) for c in competitors for f in c.rss]
        self.limit = limit

    def available(self) -> bool:
        return bool(self.feeds)

    def fetch(self, since: datetime) -> list[RawItem]:
        out = []
        with http_client() as c:
            for url, competitor in self.feeds:
                r = c.get(url)
                r.raise_for_status()
                for e in feedparser.parse(r.content).entries[: self.limit]:
                    out.append(RawItem("rss", e.get("link", ""), e.get("title", ""),
                                       e.get("summary", ""), _parse_dt(e.get("published_parsed")), competitor))
        return out


class HackerNewsSource:
    key = "hackernews"
    URL = "https://hn.algolia.com/api/v1/search_by_date"

    def __init__(self, queries: list[str], limit: int):
        self.queries, self.limit = queries, limit

    def available(self) -> bool:
        return bool(self.queries)

    def fetch(self, since: datetime) -> list[RawItem]:
        out = []
        with http_client() as c:
            for q in self.queries:
                r = c.get(self.URL, params={"query": q, "tags": "story", "hitsPerPage": self.limit,
                                            "numericFilters": f"created_at_i>{int(since.timestamp())}"})
                r.raise_for_status()
                for h in r.json().get("hits", []):
                    url = h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}"
                    out.append(RawItem("hackernews", url, h.get("title") or "", h.get("story_text") or "",
                                       _parse_dt(h.get("created_at_i")),
                                       extra={"points": h.get("points", 0), "comments": h.get("num_comments", 0)}))
        return out


class RedditSource:
    """Reads /new from configured subreddits via the official OAuth API (app-only token)."""
    key = "reddit"

    def __init__(self, subreddits: list[str], limit: int):
        self.subreddits, self.limit = subreddits, limit

    def available(self) -> bool:
        return bool(self.subreddits and os.getenv("REDDIT_CLIENT_ID") and os.getenv("REDDIT_CLIENT_SECRET"))

    def fetch(self, since: datetime) -> list[RawItem]:
        ua = os.getenv("REDDIT_USER_AGENT", "teleon-marketing-agent/0.1")
        out = []
        with http_client() as c:
            tok = c.post("https://www.reddit.com/api/v1/access_token",
                         auth=(os.environ["REDDIT_CLIENT_ID"], os.environ["REDDIT_CLIENT_SECRET"]),
                         data={"grant_type": "client_credentials"}, headers={"User-Agent": ua})
            tok.raise_for_status()
            h = {"Authorization": f"bearer {tok.json()['access_token']}", "User-Agent": ua}
            for sub in self.subreddits:
                r = c.get(f"https://oauth.reddit.com/r/{sub}/new", params={"limit": self.limit}, headers=h)
                r.raise_for_status()
                for ch in r.json()["data"]["children"]:
                    d = ch["data"]
                    out.append(RawItem("reddit", "https://www.reddit.com" + d["permalink"], d["title"],
                                       d.get("selftext", ""), _parse_dt(d.get("created_utc")),
                                       extra={"points": d.get("score", 0), "comments": d.get("num_comments", 0),
                                              "subreddit": sub}))
                time.sleep(1)  # well under the 100 req/min OAuth limit
        return out
