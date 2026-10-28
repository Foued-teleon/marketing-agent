"""Step 2 - write the posts: analysis (1 LLM call, cached), posts (1 call, text + image idea per post),
Claude image prompts and guard checks (0 calls)."""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3

from pydantic import BaseModel, ValidationError

from ..audit import audit
from ..config import Settings
from ..db import now_iso
from ..llm.client import LLM
from ..llm.prompts import ANALYZE_SCHEMA, analyze_prompt, plan_prompt, plan_schema
from .guards import check_post
from .images import claude_image_prompt

log = logging.getLogger("mktagent.plan")


class DraftPost(BaseModel):
    platform: str
    target: str = ""
    title: str = ""
    body: str
    image_idea: str = ""
    hashtags: list[str] = []
    rationale: str = ""
    source_item_ids: list[int] = []


# ---- analysis -----------------------------------------------------------------------------------

def analyze(conn: sqlite3.Connection, s: Settings, llm: LLM, items: list[dict]) -> tuple[int, dict]:
    """Cached by the exact set of input items: re-running on unchanged research costs nothing."""
    input_hash = hashlib.sha256(json.dumps(sorted(i["content_hash"] for i in items)).encode()).hexdigest()
    row = conn.execute("SELECT id, insights_json FROM analyses WHERE input_hash=?", (input_hash,)).fetchone()
    if row:
        audit(conn, "agent", "analysis.cache_hit", "analysis", row["id"])
        return row["id"], json.loads(row["insights_json"])

    system, user = analyze_prompt(s.brand, items, [c.name for c in s.research.competitors])
    insights = llm.json_call("analyze", system, user, ANALYZE_SCHEMA)
    valid = {i["id"] for i in items}
    # Drop any citation the model invented.
    for key in ("topics", "formats", "competitor_moves"):
        for x in insights.get(key, []):
            x["item_ids"] = [i for i in x.get("item_ids", []) if i in valid]
    insights["key_facts"] = [f for f in insights.get("key_facts", []) if f.get("item_id") in valid]
    cur = conn.execute(
        "INSERT INTO analyses(input_hash, model, insights_json, item_ids_json, created_at) VALUES(?,?,?,?,?)",
        (input_hash, s.llm.model_for("analyze"), json.dumps(insights), json.dumps(sorted(valid)), now_iso()),
    )
    audit(conn, "agent", "analysis.created", "analysis", cur.lastrowid, items=sorted(valid))
    return cur.lastrowid, insights


# ---- posts --------------------------------------------------------------------------------------

def _platform_brief(s: Settings) -> dict[str, dict]:
    return {n: {"n_posts": c.posts_per_run, "targets": c.targets, "max_chars": c.max_chars,
                "max_hashtags": c.max_hashtags}
            for n, c in s.platforms.items() if c.enabled and c.posts_per_run > 0}


def make_posts(conn: sqlite3.Connection, s: Settings, llm: LLM, run_id: int, insights: dict,
               items: list[dict]) -> list[dict]:
    """Write posts_per_run posts per enabled platform, each with a Claude image prompt and its checks.
    Stored in generated_posts (so later nights avoid repeating them) and returned for the spreadsheet."""
    platforms = _platform_brief(s)
    if not platforms:
        audit(conn, "agent", "posts.none_requested", "run", run_id)
        return []
    n_total = sum(p["n_posts"] for p in platforms.values())
    recent = conn.execute("SELECT title, body FROM generated_posts ORDER BY id DESC LIMIT ?",
                          (max(s.planning.recent_posts_context, 30),)).fetchall()
    system, user = plan_prompt(s.brand, insights, platforms,
                               [r["title"] or r["body"][:80] for r in recent[:s.planning.recent_posts_context]],
                               n_total, items)
    out = llm.json_call("plan", system, user, plan_schema(list(platforms)))

    by_id = {i["id"]: i for i in items}
    hosts = {s.brand.website.lower().removeprefix("www.")} if s.brand.website else set()
    left = {n: p["n_posts"] for n, p in platforms.items()}
    posts: list[dict] = []
    for raw in out.get("posts", []):
        try:
            d = DraftPost.model_validate(raw)
        except ValidationError as e:
            audit(conn, "agent", "posts.invalid", "run", run_id, error=str(e)[:300])
            continue
        if left.get(d.platform, 0) <= 0:
            continue  # the model wrote more than this platform asked for
        left[d.platform] -= 1
        post = {
            "platform": d.platform,
            "target": d.target if d.platform == "reddit" else "company page",
            "title": d.title,
            "body": d.body,
            "hashtags": ["#" + h.lstrip("#").replace(" ", "") for h in d.hashtags if h.strip()],
            "image_prompt": claude_image_prompt(s, d.platform, d.title, d.body, d.image_idea),
            "rationale": d.rationale,
            "source_ids": [i for i in d.source_item_ids if i in by_id],
        }
        post["sources"] = [by_id[i] for i in post["source_ids"]]
        post["flags"] = check_post(post, by_id, s.brand, s.platforms.get(d.platform),
                                   [r["body"] for r in recent] + [p["body"] for p in posts],
                                   s.planning.near_duplicate_similarity, allowed_hosts=hosts)
        post["id"] = conn.execute(
            "INSERT INTO generated_posts(run_id, platform, target, title, body, hashtags_json, image_prompt,"
            " rationale, source_ids_json, flags_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, post["platform"], post["target"], post["title"], post["body"], json.dumps(post["hashtags"]),
             post["image_prompt"], post["rationale"], json.dumps(post["source_ids"]), json.dumps(post["flags"]),
             now_iso())).lastrowid
        posts.append(post)
    audit(conn, "agent", "posts.created", "run", run_id, posts=[p["id"] for p in posts])
    return posts
