"""Offline backend: deterministic, schema-valid output with zero cost. Used by the automated tests only."""
from __future__ import annotations

import json
import re

from .client import Completion


class StubBackend:
    def __init__(self):
        self.calls: list[dict] = []

    def complete(self, *, model, system, user, schema, max_tokens, effort) -> Completion:
        self.calls.append({"model": model, "system": system, "user": user, "max_tokens": max_tokens})
        props = schema.get("properties", {})
        if "articles" in props:
            out = {"articles": [{"id": a["id"], "summary": f"Summary of: {a['title'][:80]}.",
                                 "why_it_matters": "Relevant to AI agent governance.", "topic": "AI governance"}
                                for a in json.loads(user)]}
        elif "posts" in props:
            out = self._plan(user, props["posts"]["items"]["properties"]["platform"]["enum"])
        elif "topics" in props:
            out = self._analyze(user)
        else:
            out = {}
        text = json.dumps(out)
        return Completion(text=text, tokens_in=len(system + user) // 4, tokens_out=len(text) // 4)

    @staticmethod
    def _analyze(user: str) -> dict:
        items = re.findall(r"^\[(\d+)\] \(([^)]*)\) (.+?) - (.*)$", user, flags=re.M)
        ids = [int(i[0]) for i in items]
        return {
            "topics": [{"topic": t[2][:60], "why": "appears in recent research", "item_ids": [int(t[0])]}
                       for t in items[:3]],
            "formats": [{"format": "practical how-to thread", "item_ids": ids[:2]}],
            "competitor_moves": [{"competitor": t[1].split("|")[1], "summary": t[2][:80], "item_ids": [int(t[0])]}
                                 for t in items if "|" in t[1]][:3],
            "gaps": [{"gap": "few hands-on implementation examples",
                      "opportunity": "publish concrete walkthroughs"}],
            "audience_interests": ["practical guidance"],
            "key_facts": [{"fact": t[3][:120], "item_id": int(t[0])} for t in items[:3]],
        }

    @staticmethod
    def _plan(user: str, platforms: list[str]) -> dict:
        data = json.loads(user)
        sources = data.get("sources", [])
        posts = []
        plan = [p for p in platforms for _ in range(data["platforms"].get(p, {}).get("n_posts", 1))]
        for i, platform in enumerate(plan[: data.get("n_posts", len(plan))]):
            src = sources[i % len(sources)] if sources else None
            topic = src["title"] if src else "AI agent governance"
            target = (data["platforms"][platform].get("targets") or [""])[0]
            posts.append({
                "platform": platform,
                "target": target,
                "title": f"What '{topic[:60]}' means for teams shipping AI agents",
                "body": f"Idea {i + 1}: a practical take on {topic}. Here is what engineering teams "
                        f"can check this week to keep their AI agents auditable and policy-compliant.",
                "image_idea": "An agent icon passing through a policy checkpoint into an audit log",
                "hashtags": ["#AIGovernance"] if data["platforms"][platform].get("max_hashtags") else [],
                "rationale": "Practical, timely topic drawn from this week's research.",
                "source_item_ids": [src["id"]] if src else [],
            })
        return {"posts": posts}
