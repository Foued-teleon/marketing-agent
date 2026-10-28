"""The output of a run: one Excel file in output/, plus the same tables as CSV.

  teleon-research-<date>.xlsx   sheets "Articles" (one row per article, with its AI summary),
                                "Posts" (suggested posts with Claude image prompts) and "Research" (topics,
                                competitor moves and facts behind the posts)
  articles-<date>.csv, posts-<date>.csv

Each run writes new files, so a spreadsheet left open in Excel never blocks the next run."""
from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .config import Settings
from .planning.guards import summary

PLATFORM_NAMES = {"linkedin": "LinkedIn", "reddit": "Reddit"}
SOURCE_NAMES = {"news": "News", "competitor_blog": "Competitor blog", "page_change": "Competitor page change",
                "hackernews": "Hacker News", "reddit": "Reddit", "rss": "RSS feed", "web": "Web search",
                "linkedin": "LinkedIn (search)", "mock": "Sample"}
ARTICLE_COLUMNS = [  # (header, width in Excel)
    ("#", 5), ("Date", 11), ("Source", 16), ("Competitor", 14), ("Title", 45), ("Summary", 70),
    ("Why it matters", 45), ("Topic", 18), ("Summary based on", 13), ("Link", 50),
]
COLUMNS = [
    ("#", 5), ("Platform", 11), ("Where to post", 16), ("Title", 34), ("Post text", 70), ("Hashtags", 22),
    ("Claude image prompt", 70), ("Checks", 34), ("Why this post", 34), ("Sources", 45),
]


def source_label(a: dict) -> str:
    """'techcrunch.com' for news with a publisher link, else the kind of source."""
    host = urlsplit(a["url_canonical"]).netloc.removeprefix("www.")
    if a["source"] == "news" and host and host != "news.google.com":
        return host
    return SOURCE_NAMES.get(a["source"], a["source"])


def article_rows(articles: list[dict]) -> list[list[str]]:
    return [[str(n), (a.get("published_at") or a.get("fetched_at") or "")[:10],
             source_label(a),
             a.get("competitor") or "", a["title"], a["summary"], a.get("why_it_matters", ""), a.get("topic", ""),
             "full article" if a.get("based_on") == "article" else "headline only", a["url_canonical"]]
            for n, a in enumerate(articles, 1)]


def rows(posts: list[dict]) -> list[list[str]]:
    return [[str(n), PLATFORM_NAMES.get(p["platform"], p["platform"].title()), p["target"], p["title"], p["body"],
             " ".join(p["hashtags"]), p["image_prompt"], summary(p["flags"]), p["rationale"],
             "\n".join(f"{x['title']} - {x['url_canonical']}" for x in p["sources"])]
            for n, p in enumerate(posts, 1)]


def research_rows(insights: dict, items: list[dict]) -> list[list[str]]:
    by_id = {i["id"]: i for i in items}

    def refs(ids):
        return ", ".join(by_id[i]["url_canonical"] for i in ids if i in by_id)

    out = [["Topic", t["topic"], t["why"], refs(t["item_ids"])] for t in insights.get("topics", [])]
    out += [["Competitor", c["competitor"], c["summary"], refs(c["item_ids"])]
            for c in insights.get("competitor_moves", [])]
    out += [["Opportunity", g["gap"], g["opportunity"], ""] for g in insights.get("gaps", [])]
    out += [["Fact", f["fact"], "", refs([f["item_id"]])] for f in insights.get("key_facts", [])]
    return out


def _excel_safe(v: str) -> str:
    # A cell starting with = + - @ would be run as a formula by Excel; research text is untrusted.
    return "'" + v if v[:1] in ("=", "+", "-", "@") else v


def _sheet(wb, title: str, columns: list[tuple[str, int]], data: list[list[str]], first: bool = False):
    from openpyxl.styles import Alignment, Font, PatternFill

    ws = wb.active if first else wb.create_sheet(title)
    ws.title = title
    ws.append([h for h, _ in columns])
    for i, (_, width) in enumerate(columns, 1):
        c = ws.cell(row=1, column=i)
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="0C0C0A")
        ws.column_dimensions[c.column_letter].width = width
    for r in data:
        ws.append([_excel_safe(v) for v in r])
    wrap = Alignment(wrap_text=True, vertical="top")
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = wrap
    ws.freeze_panes = "B2"
    return ws


def _csv(path: Path, columns: list[tuple[str, int]], data: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as f:  # BOM: Excel opens it as UTF-8
        w = csv.writer(f)
        w.writerow([h for h, _ in columns])
        w.writerows([[_excel_safe(v) for v in r] for r in data])


def write(s: Settings, articles: list[dict], posts: list[dict], insights: dict, items: list[dict],
          now: datetime | None = None) -> dict[str, Path]:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    now = now or datetime.now(ZoneInfo(s.timezone))
    s.output_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{now:%Y-%m-%d_%H%M}"
    files = {"xlsx": s.output_dir / f"teleon-research-{stamp}.xlsx"}

    wb = Workbook()
    _sheet(wb, "Articles", ARTICLE_COLUMNS, article_rows(articles), first=True)
    ws = _sheet(wb, "Posts", COLUMNS, rows(posts))
    for row in ws.iter_rows(min_row=2):
        if row[7].value != "OK":
            row[7].font = Font(bold=True, color="B42318" if str(row[7].value).startswith("FIX") else "B54708")
    _sheet(wb, "Research", [("Type", 14), ("What", 50), ("Details", 70), ("Sources", 60)],
           research_rows(insights, items))
    wb.save(files["xlsx"])

    if articles:
        files["articles_csv"] = s.output_dir / f"articles-{stamp}.csv"
        _csv(files["articles_csv"], ARTICLE_COLUMNS, article_rows(articles))
    if posts:
        files["posts_csv"] = s.output_dir / f"posts-{stamp}.csv"
        _csv(files["posts_csv"], COLUMNS, rows(posts))
    return files
