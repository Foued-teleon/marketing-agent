"""Offline sample source so the full pipeline can run without any API key."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .base import RawItem

_SAMPLES = [
    ("web", "https://example.org/news/eu-ai-act-timeline", "EU AI Act obligations for general-purpose AI start applying",
     "Providers of general-purpose AI models face new transparency and documentation obligations under the EU AI Act.", None),
    ("hackernews", "https://example.org/blog/prompt-injection-agents", "Prompt injection is the top risk for tool-using agents",
     "Engineers discuss how tool-using agents can be hijacked through untrusted content and why output filtering is not enough.", None),
    ("linkedin", "https://www.linkedin.com/posts/example-competitor_ai-governance", "ExampleCompetitor launches an AI policy dashboard",
     "ExampleCompetitor announced a dashboard for AI usage policies aimed at compliance teams.", "ExampleCompetitor"),
    ("reddit", "https://www.reddit.com/r/LocalLLaMA/comments/abc/audit_logs", "How are you auditing what your agents actually do?",
     "Thread asking how teams log and review LLM agent actions in production; many replies mention ad-hoc logging.", None),
    ("rss", "https://example.org/security/llm-guardrails-patterns", "Five guardrail patterns for LLM applications",
     "An overview of input validation, output filtering, policy engines, human review and audit logging for LLM apps.", None),
]


class MockSource:
    key = "mock"

    def available(self) -> bool:
        return True

    def fetch(self, since: datetime) -> list[RawItem]:
        now = datetime.now(timezone.utc)
        return [RawItem(s, u, t, x, now - timedelta(hours=i + 1), comp)
                for i, (s, u, t, x, comp) in enumerate(_SAMPLES)]
