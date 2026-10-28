"""Article summaries, by the cheap model (Haiku by default; `llm.use_large_for` never includes this step).

For each of the best-ranked new articles the page is read politely (robots.txt, size cap, pacing) and only
its paragraphs, cut to `summaries.article_chars`, are sent - in batches, with a strict JSON schema. When a
page can't be read (paywall, robots, Google News link), the headline and feed text are summarised instead
and the row says so. Summaries are stored, so an article is never summarised twice."""
from __future__ import annotations

import json
import logging
import sqlite3

from ..audit import audit
from ..config import Settings
from ..db import now_iso
from ..llm.client import LLM
from .sources.web import Fetcher, article_text

log = logging.getLogger("mktagent.summarize")

MIN_ARTICLE_CHARS = 400  # less than this is a cookie wall or an index page, not an article
NOT_READABLE_HOSTS = ("news.google.com",)  # JavaScript redirects: the page is not the article

SUMMARY_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["articles"], "properties": {
    "articles": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["id", "summary", "why_it_matters", "topic"],
        "properties": {"id": {"type": "integer"}, "summary": {"type": "string"},
                       "why_it_matters": {"type": "string"}, "topic": {"type": "string"}}}}}}


def _system(s: Settings) -> str:
    return (f"You summarise articles for the marketing team of {s.brand.name}: {s.brand.one_liner}\n"
            "For each article: summary = 2-3 plain sentences on what it says, using ONLY the text given "
            "(never add facts, numbers or quotes that are not in it); why_it_matters = one sentence on why "
            f"it matters to {s.brand.name} or its audience, or 'Not directly relevant' if it doesn't; "
            "topic = 2-4 words. Return one entry per article id.")


def read_articles(items: list[dict], chars: int, fetcher: Fetcher | None = None) -> dict[int, tuple[str, str]]:
    """item id -> (text, 'article' | 'snippet')."""
    own = fetcher is None
    f = fetcher or Fetcher()
    out = {}
    try:
        for it in items:
            url = it["url_canonical"]
            text = ""
            if not any(h in url for h in NOT_READABLE_HOSTS):
                r = f.get(url)
                if r is not None and "html" in r.headers.get("content-type", "html"):
                    text = article_text(r.text, chars)
            if len(text) >= MIN_ARTICLE_CHARS:
                out[it["id"]] = (text, "article")
            else:
                out[it["id"]] = (f"{it['title']}. {it['snippet']}"[:chars], "snippet")
    finally:
        if own:
            f.close()
    return out


def summarize(conn: sqlite3.Connection, s: Settings, llm: LLM, run_id: int, items: list[dict],
              fetcher: Fetcher | None = None) -> list[dict]:
    """Summaries for `items` (new ones are written, existing ones reused), in ranking order."""
    if not s.summaries.enabled or not items:
        return []
    items = items[: s.summaries.max_articles]
    have = {r["item_id"] for r in conn.execute(
        f"SELECT item_id FROM article_summaries WHERE item_id IN ({','.join('?' * len(items))})",
        [i["id"] for i in items])}
    todo = [i for i in items if i["id"] not in have]
    texts = read_articles(todo, s.summaries.article_chars, fetcher) if todo else {}
    model = s.llm.model_for("summarize")
    for start in range(0, len(todo), max(1, s.summaries.batch_size)):
        batch = todo[start:start + s.summaries.batch_size]
        user = json.dumps([{"id": i["id"], "title": i["title"], "source": i.get("competitor") or i["source"],
                            "text": texts[i["id"]][0]} for i in batch], ensure_ascii=False, separators=(",", ":"))
        out = llm.json_call("summarize", _system(s), user, SUMMARY_SCHEMA)
        wanted = {i["id"] for i in batch}
        for a in out.get("articles", []):
            if a.get("id") in wanted and a.get("summary", "").strip():
                wanted.discard(a["id"])
                conn.execute(
                    "INSERT OR IGNORE INTO article_summaries(item_id, summary, why_it_matters, topic, based_on,"
                    " model, run_id, created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (a["id"], a["summary"].strip(), a.get("why_it_matters", "").strip(), a.get("topic", "").strip(),
                     texts[a["id"]][1], model, run_id, now_iso()))
        if wanted:
            log.warning("no summary returned for items %s", sorted(wanted))
    audit(conn, "agent", "summaries.created", "run", run_id, new=len(todo), reused=len(have))
    rows = {r["item_id"]: dict(r) for r in conn.execute(
        f"SELECT * FROM article_summaries WHERE item_id IN ({','.join('?' * len(items))})", [i["id"] for i in items])}
    return [{**i, **rows[i["id"]]} for i in items if i["id"] in rows]
