"""Compact prompts and JSON schemas. Keep these short: every byte is paid for on every run."""
from __future__ import annotations

import json

from ..config import Brand


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or list(props),
            "additionalProperties": False}


_STR = {"type": "string"}
_INTS = {"type": "array", "items": {"type": "integer"}}
_STRS = {"type": "array", "items": _STR}

ANALYZE_SCHEMA = _obj({
    "topics": {"type": "array", "items": _obj({"topic": _STR, "why": _STR, "item_ids": _INTS})},
    "formats": {"type": "array", "items": _obj({"format": _STR, "item_ids": _INTS})},
    "competitor_moves": {"type": "array", "items": _obj({"competitor": _STR, "summary": _STR, "item_ids": _INTS})},
    "gaps": {"type": "array", "items": _obj({"gap": _STR, "opportunity": _STR})},
    "audience_interests": _STRS,
    "key_facts": {"type": "array", "items": _obj({"fact": _STR, "item_id": {"type": "integer"}})},
})


def plan_schema(platforms: list[str]) -> dict:
    return _obj({"posts": {"type": "array", "items": _obj({
        "platform": {"type": "string", "enum": platforms},
        "target": _STR,
        "title": _STR,
        "body": _STR,
        "image_idea": _STR,
        "hashtags": _STRS,
        "rationale": _STR,
        "source_item_ids": _INTS,
    })}})


def analyze_prompt(brand: Brand, items: list[dict], competitors: list[str]) -> tuple[str, str]:
    system = (
        f"You are a market analyst for {brand.name}: {brand.one_liner}\n"
        "Analyze ONLY the research items given. Never invent facts, numbers or sources. "
        "Cite item ids for every claim. key_facts must be near-verbatim from an item snippet. "
        "Be concise: max 6 topics, 4 formats, 6 gaps, 8 key_facts."
    )
    lines = [f"Competitors: {', '.join(competitors) or 'none'}", "Items:"]
    for it in items:
        tag = it["source"] + (f"|{it['competitor']}" if it.get("competitor") else "")
        lines.append(f"[{it['id']}] ({tag}) {it['title']} - {it['snippet']}")
    return system, "\n".join(lines)


def brand_card(brand: Brand) -> str:
    """Compact, stable brand block (identical across runs so it is prompt-cacheable)."""
    return json.dumps({
        "name": brand.name, "about": brand.one_liner, "audiences": brand.audiences,
        "voice": brand.voice, "do": brand.do, "dont": brand.dont,
        "banned_phrases": brand.banned_phrases, "allowed_claims": brand.claims_allowlist,
        "community_rules": brand.community_rules,
    }, ensure_ascii=False, separators=(",", ":"))


def plan_prompt(brand: Brand, insights: dict, platforms: dict[str, dict], recent_titles: list[str],
                n_posts: int, fact_items: list[dict]) -> tuple[str, str]:
    system = (
        "You write social media posts that a marketer will publish by hand. Brand guidelines (JSON):\n"
        + brand_card(brand) + "\n"
        "Rules: use ONLY facts from the provided insights/sources or allowed_claims. "
        "No invented statistics, customers, quotes or testimonials. Every post must list "
        "source_item_ids it relies on. Respect each platform's max_chars, max_hashtags and "
        "community rules. Do not repeat recent topics. Reddit: value first, no hard sell, a clear title. "
        "Write exactly platforms[x].n_posts posts for each platform. "
        "image_idea: one sentence describing a simple visual for the post (no text, no numbers). "
        "target: for Reddit, the best subreddit from targets. rationale: one sentence on why it should perform well."
    )
    user = json.dumps({
        "n_posts": n_posts,
        "platforms": platforms,
        "insights": insights,
        "sources": [{"id": f["id"], "title": f["title"]} for f in fact_items],
        "recent_titles": recent_titles,
    }, ensure_ascii=False, separators=(",", ":"))
    return system, user
