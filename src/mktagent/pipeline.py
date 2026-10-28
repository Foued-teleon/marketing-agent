"""The whole agent, headless:
  1 research   collect -> rank (plain code, free)
  2 summarise  the best new articles, by the cheap model
  3 posts      analyse -> suggested posts + Claude image prompts + checks
  4 deliver    Excel/CSV in output/, then the email with the Excel attached
Steps 2-4 run only when the research found something new."""
from __future__ import annotations

import logging
import sqlite3

from . import export, mailer
from .audit import audit
from .config import Settings, redact
from .db import get_setting, now_iso, set_setting
from .llm.client import LLM, BudgetExceeded
from .planning.guards import has_blocking
from .planning.planner import analyze, make_posts
from .research.collect import build_sources, collect, top_items
from .research.summarize import summarize
from .research.sources.base import Source

log = logging.getLogger("mktagent.pipeline")


def _start_run(conn, kind: str) -> int:
    return conn.execute("INSERT INTO runs(kind, started_at) VALUES(?,?)", (kind, now_iso())).lastrowid


def _finish_run(conn, run_id: int, status: str, error: str | None = None) -> None:
    conn.execute("UPDATE runs SET finished_at=?, status=?, error=? WHERE id=?",
                 (now_iso(), status, redact(error)[:1000] if error else None, run_id))


def run_research(conn: sqlite3.Connection, s: Settings, offline: bool = False) -> dict:
    """Collect only (no LLM, zero cost): useful to test sources and tune keywords."""
    run_id = _start_run(conn, "research")
    srcs = build_sources(s, conn, offline=offline)
    new_ids = collect(conn, s, run_id, srcs)
    rows = conn.execute(f"SELECT source, COUNT(*) n, ROUND(AVG(relevance),2) avg FROM research_items WHERE id IN"
                        f" ({','.join('?' * len(new_ids)) or 'NULL'}) GROUP BY source", new_ids).fetchall()
    relevant = conn.execute(f"SELECT COUNT(*) n FROM research_items WHERE id IN ({','.join('?' * len(new_ids)) or 'NULL'})"
                            f" AND relevance >= ?", (*new_ids, s.research.min_relevance)).fetchone()["n"]
    _finish_run(conn, run_id, "ok")
    return {"run_id": run_id, "sources": [x.key for x in srcs], "new_items": len(new_ids),
            "relevant": relevant, "by_source": {r["source"]: {"new": r["n"], "avg_relevance": r["avg"]} for r in rows}}


def run_nightly(conn: sqlite3.Connection, s: Settings, sources: list[Source] | None = None,
                llm: LLM | None = None, offline: bool = False) -> dict:
    """Research -> summaries -> posts -> spreadsheet -> email. Guarded by a run lock; runs interrupted by a
    crash are closed."""
    from .ops import RunLocked, acquire_lock, recover_interrupted_runs, release_lock
    try:
        acquire_lock(conn, "nightly")
    except RunLocked as e:
        audit(conn, "agent", "run.locked", "run", "", reason=str(e))
        return {"status": "locked", "error": str(e)}
    try:
        recover_interrupted_runs(conn)
        return _research_and_plan(conn, s, sources, llm, offline)
    finally:
        release_lock(conn, "nightly")


def _research_and_plan(conn: sqlite3.Connection, s: Settings, sources: list[Source] | None, llm: LLM | None,
                       offline: bool) -> dict:
    run_id = _start_run(conn, "nightly")
    audit(conn, "agent", "run.started", "run", run_id, offline=offline, provider=s.llm.provider)
    llm = llm or LLM(s, conn, run_id=run_id)
    llm.run_id = run_id
    result: dict = {"run_id": run_id}
    try:
        srcs = sources if sources is not None else build_sources(s, conn, offline=offline)
        if not srcs:
            audit(conn, "agent", "research.no_sources", "run", run_id,
                  hint="configure BRAVE_API_KEY / rss_feeds / hackernews_queries, or use --offline")
        result["new_items"] = len(collect(conn, s, run_id, srcs))

        # Only items not analyzed before are sent to the model.
        last_id = int(get_setting(conn, "last_analyzed_item_id", "0"))
        pending = [r["id"] for r in conn.execute("SELECT id FROM research_items WHERE id > ?", (last_id,))]
        if not pending:
            audit(conn, "agent", "run.nothing_new", "run", run_id)
            _finish_run(conn, run_id, "ok")
            return result | {"status": "nothing_new"} | _send_empty(conn, s, run_id)
        items = top_items(conn, pending, s.research.top_k, min_relevance=s.research.min_relevance)
        if not items:
            audit(conn, "agent", "run.nothing_relevant", "run", run_id, candidates=len(pending),
                  min_relevance=s.research.min_relevance)
            set_setting(conn, "last_analyzed_item_id", str(max(pending)))
            _finish_run(conn, run_id, "ok")
            return result | {"status": "nothing_relevant"} | _send_empty(conn, s, run_id)

        articles = summarize(conn, s, llm, run_id, items)
        insights, posts = {}, []
        if any(c.enabled and c.posts_per_run > 0 for c in s.platforms.values()):
            _, insights = analyze(conn, s, llm, items)
            posts = make_posts(conn, s, llm, run_id, insights, items)
        set_setting(conn, "last_analyzed_item_id", str(max(pending)))
        if not articles and not posts:
            _finish_run(conn, run_id, "ok")
            return result | {"status": "no_output"}

        files = export.write(s, articles, posts, insights, items)
        xlsx = files["xlsx"]
        if posts:
            conn.execute(f"UPDATE generated_posts SET file=? WHERE id IN ({','.join('?' * len(posts))})",
                         (xlsx.name, *[p["id"] for p in posts]))
        audit(conn, "agent", "export.written", "run", run_id, file=xlsx.name, articles=len(articles), posts=len(posts))
        _finish_run(conn, run_id, "ok")
        result |= {"status": "ok", "articles": len(articles), "posts": len(posts), "file": str(xlsx.resolve()),
                   "csv": [str(f.resolve()) for k, f in files.items() if k != "xlsx"],
                   "to_fix": sum(has_blocking(p["flags"]) for p in posts)}
        return result | deliver(conn, s, run_id, articles, posts, xlsx)
    except BudgetExceeded as e:
        audit(conn, "agent", "run.budget_exceeded", "run", run_id, error=str(e))
        _finish_run(conn, run_id, "aborted", str(e))
        return result | {"status": "budget_exceeded", "error": str(e)}
    except Exception as e:
        audit(conn, "agent", "run.error", "run", run_id, error=redact(repr(e))[:500])
        _finish_run(conn, run_id, "error", repr(e))
        raise


def deliver(conn: sqlite3.Connection, s: Settings, run_id: int | None, articles: list[dict], posts: list[dict],
            xlsx) -> dict:
    """Email the digest with the Excel attached. A failed email never loses the file: it stays in output/
    and `mktagent send-email` sends it again."""
    if not s.email.enabled:
        return {"email": "off"}
    subject, html_body, text = mailer.digest(s, articles, posts, xlsx.name)
    try:
        mailer.send(s, subject, html_body, text, [xlsx])
    except mailer.MailError as e:
        audit(conn, "agent", "email.failed", "run", run_id or "", error=str(e))
        return {"email": f"failed: {e}"}
    audit(conn, "agent", "email.sent", "run", run_id or "", recipients=len(s.email.to), file=xlsx.name)
    return {"email": "sent"}


def _send_empty(conn: sqlite3.Connection, s: Settings, run_id: int) -> dict:
    if not (s.email.enabled and s.email.send_when_empty):
        return {}
    try:
        mailer.send(s, *mailer.nothing_new(s))
    except mailer.MailError as e:
        audit(conn, "agent", "email.failed", "run", run_id, error=str(e))
        return {"email": f"failed: {e}"}
    return {"email": "sent"}


def latest_export(conn: sqlite3.Connection, s: Settings) -> tuple[list[dict], list[dict], object] | None:
    """The newest spreadsheet with its articles and posts, for `send-email` (resend after a mail failure)."""
    files = sorted(s.output_dir.glob("teleon-research-*.xlsx"))
    if not files:
        return None
    row = conn.execute("SELECT entity_id FROM audit_log WHERE action='export.written' AND details_json LIKE ?"
                       " ORDER BY id DESC LIMIT 1", (f'%"{files[-1].name}"%',)).fetchone()
    articles: list[dict] = []
    posts: list[dict] = []
    if row:
        rid = int(row["entity_id"])
        articles = [dict(r) for r in conn.execute(
            "SELECT i.*, a.summary, a.why_it_matters, a.topic, a.based_on FROM article_summaries a"
            " JOIN research_items i ON i.id = a.item_id WHERE a.run_id=? ORDER BY i.score DESC", (rid,))]
        posts = [dict(r) for r in conn.execute("SELECT platform, target, title, body FROM generated_posts"
                                               " WHERE run_id=? ORDER BY id", (rid,))]
    return articles, posts, files[-1]
