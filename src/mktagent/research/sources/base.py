"""Research source interface. Sources only use official APIs or public feeds - no scraping of
platforms whose terms forbid it (e.g. LinkedIn is covered via search-engine snippets only)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

import httpx

USER_AGENT = "teleon-marketing-agent/0.1 (+local research bot)"


@dataclass
class RawItem:
    source: str
    url: str
    title: str
    text: str = ""
    published_at: datetime | None = None
    competitor: str | None = None
    extra: dict = field(default_factory=dict)


class Source(Protocol):
    key: str

    def available(self) -> bool: ...

    def fetch(self, since: datetime) -> list[RawItem]: ...


def http_client() -> httpx.Client:
    return httpx.Client(timeout=20, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
