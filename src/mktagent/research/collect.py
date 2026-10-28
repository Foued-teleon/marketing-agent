"""Collect -> normalize -> dedupe -> store only NEW items -> rank. No LLM involved."""
from __future__ import annotations

import logging
import math
import sqlite3
from datetime import datetime, timedelta, timezone

from ..audit import audit
from ..config import Settings, redact
from ..db import now_iso
from .sources.base import RawItem, Source
from .sources.feeds import BraveSource, HackerNewsSource, RedditSource, RSSSource
from .sources.mock import MockSource
from .sources.web import BingNewsSource, CompetitorSiteSource, GoogleNewsSource, PageWatchSource
from .textutil import canonical_url, clean, content_hash, hamming, simhash, snippet, stems, words

log = logging.getLogger("mktagent.research")

SOURCE_WEIGHT = {"page_change": 1.6, "competitor_blog": 1.3, "linkedin": 1.3, "reddit": 1.2, "hackernews": 1.2,
                 "news": 1.1, "web": 1.0, "rss": 1.0, "mock": 1.0}
SOURCE_LABEL = {"page_change": "Competitor page change", "competitor_blog": "Competitor blog", "linkedin": "LinkedIn (search)",
                "reddit": "Reddit", "hackernews": "Hacker News", "news": "Google News", "web": "Web search (Brave)",
                "rss": "RSS feeds", "brave": "Web search (Brave)", "competitor_site": "Competitor blogs",
                "page_watch": "Watched pages", "bing_news": "Bing News", "mock": "Sample data"}


def build_sources(s: Settings, conn: sqlite3.Connection | None = None, offline: bool = False) -> list[Source]:
    if offline:
        return [MockSource()]
    r = s.research
    srcs: list[Source] = [
        BraveSource(r.keywords, r.linkedin_keywords, r.competitors, r.max_items_per_source),
        RSSSource(r.rss_feeds, r.competitors, r.max_items_per_source),
        HackerNewsSource(r.hackernews_queries, r.max_items_per_source),
        RedditSource(r.subreddits, r.max_items_per_source),
    ]
    if r.bing_news:
        srcs.append(BingNewsSource(r.keywords, r.competitors, min(r.max_items_per_source, 10), r.news_language))
    if r.google_news:
        srcs.append(GoogleNewsSource(r.keywords, r.competitors, min(r.max_items_per_source, 10), r.news_language))
    if conn is not None:
        if r.discover_competitor_feeds:
            srcs.append(CompetitorSiteSource(conn, r.competitors, r.max_items_per_source))
        srcs.append(PageWatchSource(conn, r.competitors))
    return [x for x in srcs if x.available()]


def excluded(text: str, exclude: list[str]) -> str | None:
    low = " " + " ".join(words(text)) + " "
    for x in exclude:
        if (w := " ".join(words(x))) and f" {w} " in low:
            return x
    return None


def _since(conn: sqlite3.Connection, key: str, lookback_days: int) -> datetime:
    """Window start for fetching. "New" means *not stored before* (unique URL + content hash), not
    "published after the last run": a competitor or topic added today must still surface last week's
    news about it. Already-seen items are dropped by the unique index, so nothing is processed twice
    and the model only ever sees items it has not analysed yet."""
    return datetime.now(timezone.utc) - timedelta(days=lookback_days)


def relevance(title: str, snip: str, competitor: str | None, keywords: list[str]) -> float:
    """Topical relevance only: +2 per keyword fully in the title, +1 if fully in the snippet,
    partial credit for partial matches, +1.5 for competitor content."""
    tw, sw = stems(title), stems(snip)
    rel = 0.0
    for k in keywords:
        kws = stems(k)
        if kws and kws <= tw:
            rel += 2.0
        elif kws and kws <= (tw | sw):
            rel += 1.0
        else:
            rel += 0.3 * len(kws & (tw | sw)) / max(1, len(kws))
    return round(rel + (1.5 if competitor else 0), 4)


def score_item(title: str, snip: str, source: str, competitor: str | None, published_at: datetime | None,
               keywords: list[str], extra: dict | None = None) -> float:
    """Ranking score = relevance + engagement + recency, weighted by source."""
    engagement = math.log1p((extra or {}).get("points", 0) + 2 * (extra or {}).get("comments", 0)) / 3
    age_h = (datetime.now(timezone.utc) - published_at).total_seconds() / 3600 if published_at else 72
    recency = math.exp(-max(0, age_h) / 96)
    rel = relevance(title, snip, competitor, keywords)
    return round((rel + engagement + recency) * SOURCE_WEIGHT.get(source, 1.0), 4)


def collect(conn: sqlite3.Connection, s: Settings, run_id: int, sources: list[Source]) -> list[int]:
    """Fetch from every source and insert only unseen items. Returns ids of new items."""
    new_ids: list[int] = []
    for src in sources:
        days = s.research.competitor_lookback_days if src.key == "competitor_site" else s.research.lookback_days
        since = _since(conn, src.key, days)
        started = datetime.now(timezone.utc)
        try:
            raw: list[RawItem] = src.fetch(since)
        except Exception as e:  # one failing source must not stop the run
            audit(conn, "agent", "research.source_error", "source", src.key, error=redact(str(e))[:500])
            continue
        added = dropped = 0
        for it in raw:
            if not it.title or not it.url.lower().startswith(("http://", "https://")):
                continue
            if it.published_at and it.published_at < since:
                continue  # outside the lookback window
            title = clean(it.title)[:200]
            snip = snippet(it.text or it.title, s.research.snippet_chars)
            if excluded(f"{title} {snip}", s.research.exclude_keywords):
                dropped += 1
                continue
            sc = score_item(title, snip, it.source, it.competitor, it.published_at, s.research.keywords, it.extra)
            rel = relevance(title, snip, it.competitor, s.research.keywords)
            cur = conn.execute(
                "INSERT OR IGNORE INTO research_items(source, url_canonical, content_hash, simhash, title, snippet,"
                " competitor, published_at, score, relevance, fetched_run_id, fetched_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (it.source, canonical_url(it.url), content_hash(title, snip), str(simhash(title + " " + snip)),
                 title, snip, it.competitor, it.published_at.isoformat() if it.published_at else None,
                 sc, rel, run_id, now_iso()),
            )
            if cur.rowcount:
                new_ids.append(cur.lastrowid)
                added += 1
        conn.execute(
            "INSERT INTO source_state(source_key, last_seen_at) VALUES(?,?) "
            "ON CONFLICT(source_key) DO UPDATE SET last_seen_at=excluded.last_seen_at",
            (src.key, started.isoformat()),
        )
        warnings = [redact(w)[:300] for w in getattr(src, "warnings", [])[:10]]
        audit(conn, "agent", "research.fetched", "source", src.key, fetched=len(raw), new=added, excluded=dropped,
              warnings=warnings)
    return new_ids


def top_items(conn: sqlite3.Connection, ids: list[int], k: int, max_hamming: int = 6,
              min_relevance: float = 0.0) -> list[dict]:
    """Rank new items, drop low-relevance ones and near-duplicates (simhash) so the model only sees
    the strongest, distinct stories."""
    if not ids:
        return []
    q = (f"SELECT * FROM research_items WHERE id IN ({','.join('?' * len(ids))}) AND relevance >= {float(min_relevance)}"
         " ORDER BY score DESC, id")
    kept: list[dict] = []
    hashes: list[int] = []
    for row in conn.execute(q, ids):
        h = int(row["simhash"])
        if any(hamming(h, x) <= max_hamming for x in hashes):
            continue
        hashes.append(h)
        kept.append(dict(row))
        if len(kept) >= k:
            break
    return kept
