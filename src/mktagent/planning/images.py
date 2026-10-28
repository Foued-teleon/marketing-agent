"""The image prompt column. The model writes a one-line image idea per post; this module turns it into a
complete, ready-to-paste prompt for Claude (claude.ai can create downloadable PNG files). Deterministic, so
every prompt carries the same brand style and the right size for the platform."""
from __future__ import annotations

import re

from ..config import Settings

SIZES = {
    "linkedin": "1200 x 627 px (landscape, 1.91:1 - the LinkedIn feed image size)",
    "reddit": "1200 x 900 px (4:3)",
}
STYLE = ("clean, editorial, flat illustration or typographic layout; warm off-white background #F6F2E8; "
         "near-black #0C0C0A for text and lines; one orange accent #E8731A; a modern geometric sans-serif "
         "font (like Space Grotesk); generous margins; high contrast and readable on a phone")
AVOID = ("photos of real people, other companies' logos, invented numbers, statistics or charts with data, "
         "small text, more than one headline")


def headline(title: str, body: str, words: int = 8) -> str:
    """A short on-image headline: the first sentence or clause of the title (or body), cut at a word boundary."""
    text = re.split(r"(?<=[.!?:])\s", (title or body).strip())[0].strip().strip("\"'").rstrip(".:")
    ws = text.split()
    return " ".join(ws[:words]) + ("…" if len(ws) > words else "")


def claude_image_prompt(s: Settings, platform: str, title: str, body: str, idea: str) -> str:
    size = SIZES.get(platform, "1200 x 627 px")
    name = {"linkedin": "LinkedIn", "reddit": "Reddit"}.get(platform, platform.title())
    return "\n".join([
        f"Create a downloadable PNG image, {size}, for a {name} post by {s.brand.name}.",
        f"Concept: {(idea or 'a simple visual metaphor for the post').strip().rstrip('.')}.",
        f"Headline on the image (exactly this text): \"{headline(title, body)}\"",
        f"Style: {STYLE}.",
        "Leave the bottom-left corner empty for our logo.",
        f"Do not include: {AVOID}.",
        "Return only the PNG file.",
    ])

