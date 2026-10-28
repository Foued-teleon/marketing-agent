"""Deterministic content guards, run on every post before it goes into the spreadsheet. The results fill
its "Checks" column: "fix" items must be corrected before posting, "check" items need a second look.
No LLM involved - these are the brand/safety rules we never delegate to the model."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from ..config import Brand, PlatformCfg
from ..research.textutil import jaccard, words

BLOCK, WARN = "block", "warn"

_NUM = re.compile(r"(?<![\w#])(?:[$€£]\s?)?\d[\d,.]*\s?(?:%|x\b|k\b|m\b|bn\b|million|billion|percent)?", re.I)
_QUOTE = re.compile(r"[\"“”]([^\"“”]{12,})[\"“”]")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{8,}\d(?!\w)")
_URL = re.compile(r"https?://[^\s)]+")
_HASHTAG = re.compile(r"(?<!\w)#\w+")
_TESTIMONIAL = re.compile(
    r"(our (customers?|clients?|users?) (say|love|told|tell)|testimonial|trusted by \d|"
    r"rated \d|\b(said|says) (our|a) (customer|client)|[\"“][^\"”]+[\"”]\s?[-–—]\s?[A-Z][a-z]+)", re.I)
_SUPERLATIVE = re.compile(r"\b(the best|the only|#1|number one|industry[- ]leading|world[- ]class|unmatched)\b", re.I)


@dataclass
class Flag:
    code: str
    severity: str
    message: str


def _num_tokens(text: str) -> set[str]:
    out = set()
    for m in _NUM.finditer(text):
        tok = re.sub(r"[\s,$€£]", "", m.group(0)).lower().rstrip(".")
        if re.fullmatch(r"\d", tok):  # single digits ("5 patterns") are structure, not statistics
            continue
        out.add(tok)
    return out


def check_post(post: dict, sources: dict[int, dict], brand: Brand, pcfg: PlatformCfg | None,
               recent_bodies: list[str], near_dup_threshold: float = 0.6, *, allowed_hosts: set[str] | None = None) -> list[dict]:
    flags: list[Flag] = []
    body, title = post.get("body", ""), post.get("title", "")
    full = f"{title}\n{body}"
    hashtags = list(post.get("hashtags") or [])
    cited = [sources[i] for i in (post.get("source_ids") or []) if i in sources]
    evidence = " ".join(f"{s['title']} {s['snippet']}" for s in cited) + " " + " ".join(brand.claims_allowlist)
    evidence_nums = _num_tokens(evidence)

    if pcfg is None:
        flags.append(Flag("platform_unknown", BLOCK, f"platform '{post.get('platform')}' is not configured"))
    if not body.strip():
        flags.append(Flag("empty", BLOCK, "post body is empty"))

    # Grounding: numbers and quotes must come from cited sources or the curated allowlist.
    unsupported = sorted(_num_tokens(full) - evidence_nums)
    if unsupported:
        flags.append(Flag("unsupported_number", BLOCK,
                          f"numbers not found in cited sources: {', '.join(unsupported[:5])}"))
    ev_low = evidence.lower()
    for q in _QUOTE.findall(full):
        if " ".join(words(q)) not in " ".join(words(ev_low)):
            flags.append(Flag("unsupported_quote", BLOCK, f"quote not found in sources: \"{q[:60]}\""))
    if not cited:
        flags.append(Flag("no_sources", WARN, "post cites no research source - check claims manually"))
    if _TESTIMONIAL.search(full):
        flags.append(Flag("testimonial", BLOCK, "looks like a testimonial or customer claim"))

    low = full.lower()
    for p in brand.banned_phrases:
        if p.lower() in low:
            flags.append(Flag("banned_phrase", BLOCK, f"banned phrase: '{p}'"))
    if m := _SUPERLATIVE.search(full):
        flags.append(Flag("superlative", WARN, f"unverifiable superlative: '{m.group(0)}'"))

    if _EMAIL.search(full) or _PHONE.search(full):
        flags.append(Flag("pii", BLOCK, "contains an email address or phone number"))
    source_urls = " ".join(s.get("url_canonical", "") for s in cited)
    for u in _URL.findall(full):
        host = re.sub(r"^https?://(www\.)?", "", u).split("/")[0].split(":")[0].lower()
        if host not in source_urls and host not in (allowed_hosts or set()):
            flags.append(Flag("unknown_link", WARN, f"link not from a cited source: {u[:80]}"))

    if pcfg is not None:
        total = len(body) + (sum(len(h) + 1 for h in hashtags) if hashtags else 0)
        if total > pcfg.max_chars:
            flags.append(Flag("too_long", BLOCK, f"{total} chars > {pcfg.max_chars} limit"))
        n_tags = len(set(hashtags) | set(_HASHTAG.findall(body)))
        if n_tags > pcfg.max_hashtags:
            flags.append(Flag("too_many_hashtags", BLOCK, f"{n_tags} hashtags > {pcfg.max_hashtags} limit"))

    if post.get("platform") == "reddit" and brand.name and brand.name.lower() in title.lower():
        flags.append(Flag("self_promo_title", WARN, "brand name in a Reddit title - check subreddit rules"))

    for prev in recent_bodies:
        sim = jaccard(body, prev)
        if sim >= near_dup_threshold:
            flags.append(Flag("near_duplicate", BLOCK, f"{sim:.0%} similar to a recent post"))
            break
    return [asdict(f) for f in flags]


def has_blocking(flags: list[dict]) -> bool:
    return any(f["severity"] == BLOCK for f in flags)


def summary(flags: list[dict]) -> str:
    """One line for the spreadsheet: 'OK', or 'FIX: ... | CHECK: ...'."""
    fix = [f["message"] for f in flags if f["severity"] == BLOCK]
    chk = [f["message"] for f in flags if f["severity"] != BLOCK]
    parts = ([f"FIX: {'; '.join(fix)}"] if fix else []) + ([f"CHECK: {'; '.join(chk)}"] if chk else [])
    return " | ".join(parts) or "OK"
