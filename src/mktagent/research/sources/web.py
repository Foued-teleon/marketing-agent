"""Keyless web sources: Google News and Bing News RSS, competitor blog discovery (RSS / sitemap) and page-change
watching. All of them fetch public pages only, honour robots.txt, cap response sizes and pace requests."""
from __future__ import annotations

import difflib
import hashlib
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote_plus, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import feedparser
import httpx

from ...config import Competitor
from ...db import now_iso
from ..textutil import clean
from .base import USER_AGENT, RawItem, http_client
from .feeds import _parse_dt

MAX_BYTES = 2_000_000
FEED_PATHS = ("/feed", "/rss.xml", "/feed.xml", "/atom.xml", "/blog/rss.xml", "/blog/feed", "/blog/feed.xml",
              "/news/rss.xml", "/rss", "/index.xml", "/blog/index.xml")
CONTENT_HINTS = ("blog", "news", "post", "article", "resources", "insights", "changelog", "release", "press")
_LINK_ALT = re.compile(r"<link[^>]+>", re.I)
_DROP_BLOCKS = re.compile(r"<(script|style|noscript|svg|nav|footer|header|form)\b.*?</\1>", re.I | re.S)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_META_DESC = re.compile(r'<meta[^>]+(?:name|property)=["\'](?:og:)?description["\'][^>]*>', re.I)
_CONTENT_ATTR = re.compile(r'content=["\']([^"\']*)["\']', re.I)
_PUBLISHED = (
    re.compile(r'<meta[^>]+(?:property|name|itemprop)=["\'](?:article:published_time|datePublished|pubdate|date)["\'][^>]*>', re.I),
    re.compile(r'"datePublished"\s*:\s*"([^"]+)"'),
    re.compile(r'<time[^>]+datetime=["\']([^"\']+)["\']', re.I),
)


class Fetcher:
    """Polite HTTP: robots.txt per host, size cap, per-host delay."""

    def __init__(self, delay: float = 0.6):
        self.client = http_client()
        self.robots: dict[str, RobotFileParser | None] = {}
        self.last: dict[str, float] = {}
        self.delay = delay
        self.errors: dict[str, str] = {}  # host -> last network error (not 4xx/5xx, which are answers)
        self.status: dict[str, str] = {}  # url -> "HTTP 404" for non-200 answers

    def close(self) -> None:
        self.client.close()

    def allowed(self, url: str) -> bool:
        host = urlsplit(url).netloc
        if host not in self.robots:
            rp = RobotFileParser()
            try:
                r = self.client.get(f"{urlsplit(url).scheme}://{host}/robots.txt", timeout=10)
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            except httpx.HTTPError as e:
                self.errors[host] = str(e)[:300]
                rp.parse([])
            self.robots[host] = rp
        rp = self.robots[host]
        return rp is None or rp.can_fetch(USER_AGENT, url)

    def get(self, url: str) -> httpx.Response | None:
        if not url.lower().startswith(("http://", "https://")) or not self.allowed(url):
            return None
        host = urlsplit(url).netloc
        wait = self.delay - (time.monotonic() - self.last.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        self.last[host] = time.monotonic()
        try:
            with self.client.stream("GET", url) as r:
                chunks, size = [], 0
                for chunk in r.iter_bytes():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        break
                    chunks.append(chunk)
                r._content = b"".join(chunks)  # noqa: SLF001 - capped body
                if r.status_code != 200:
                    self.status[url] = f"HTTP {r.status_code}"
                    return None
                return r
        except httpx.HTTPError as e:
            self.errors[host] = str(e)[:300]
            return None


def page_text(html: str) -> str:
    return clean(_DROP_BLOCKS.sub(" ", html))


_PARA = re.compile(r"<p\b[^>]*>(.*?)</p>", re.I | re.S)


def article_text(html: str, limit: int = 4000) -> str:
    """The article's body: its paragraphs of real sentences (menus, cookie banners and footers are short
    or outside <p>). Falls back to the page text when the page has no usable paragraphs."""
    body = _DROP_BLOCKS.sub(" ", html)
    paras = [x for x in (clean(m) for m in _PARA.findall(body)) if len(x) >= 60]
    return (" ".join(paras) or page_text(html))[:limit]


def page_meta(html: str) -> tuple[str, str]:
    title = clean(m.group(1)) if (m := _TITLE.search(html)) else ""
    desc = ""
    if (m := _META_DESC.search(html)) and (c := _CONTENT_ATTR.search(m.group(0))):
        desc = clean(c.group(1))
    return title, desc


def page_published(html: str) -> datetime | None:
    """The article's own publish date (meta tag, JSON-LD or <time>) - sitemap lastmod is often just
    the date the site was last rebuilt."""
    for i, rx in enumerate(_PUBLISHED):
        if m := rx.search(html):
            raw = m.group(1) if i else (c.group(1) if (c := _CONTENT_ATTR.search(m.group(0))) else "")
            if d := _parse_dt(raw):
                return d
    return None


# ---- Google News ---------------------------------------------------------------------------------

def _name_in(name: str, text: str) -> bool:
    """Whole-word, case-insensitive name match."""
    return re.search(r"(?<![a-z0-9])" + re.escape(name.lower()) + r"(?![a-z0-9])", text.lower()) is not None


class GoogleNewsSource:
    """Google News RSS search (public feed, no key) for keywords and competitor names."""
    key = "news"

    def __init__(self, keywords: list[str], competitors: list[Competitor], limit: int, lang: str = "en-US"):
        self.queries = [(k, None) for k in keywords] + [(f'"{c.name}"', c.name) for c in competitors]
        self.limit = limit
        self.hl = lang
        self.gl = lang.split("-")[-1].upper() if "-" in lang else "US"

    def available(self) -> bool:
        return bool(self.queries)

    def fetch(self, since: datetime) -> list[RawItem]:
        days = max(1, min(30, (datetime.now(timezone.utc) - since).days + 1))
        out = []
        with http_client() as c:
            for q, competitor in self.queries:
                url = (f"https://news.google.com/rss/search?q={quote_plus(q)}+when:{days}d"
                       f"&hl={self.hl}&gl={self.gl}&ceid={self.gl}:{self.hl.split('-')[0]}")
                r = c.get(url)
                if r.status_code != 200:
                    continue
                for e in feedparser.parse(r.content).entries[: self.limit]:
                    title = e.get("title", "")
                    publisher = (e.get("source") or {}).get("title", "")
                    if publisher and title.endswith(" - " + publisher):
                        title = title[: -len(publisher) - 3]
                    summary = clean(e.get("summary", ""))
                    # Google's summary is usually just "<headline> <publisher>": keep only real extra text.
                    for junk in (e.get("title", ""), title, publisher):
                        if junk:
                            summary = summary.replace(junk, " ")
                    summary = " ".join(summary.split())
                    # Google matches names loosely ("Holistic AI" -> any "holistic AI" story): only tag
                    # the item as competitor news when the exact name is in the headline or summary.
                    is_comp = competitor and _name_in(competitor, f"{title} {summary}")
                    if competitor and not is_comp:
                        continue
                    out.append(RawItem("news", e.get("link", ""), title,
                                       f"{publisher}: {summary}".rstrip(": ") if publisher else summary,
                                       _parse_dt(e.get("published_parsed")), competitor,
                                       extra={"publisher": publisher}))
                time.sleep(0.5)
        return out


class BingNewsSource:
    """Bing News RSS search (public feed, no key). Unlike Google News, its links carry the publisher's
    own URL, so the article itself can be read for the summary."""
    key = "bing_news"

    def __init__(self, keywords: list[str], competitors: list[Competitor], limit: int, lang: str = "en-US"):
        self.queries = [(f'"{k}"', None) for k in keywords] + [(f'"{c.name}"', c.name) for c in competitors]
        self.limit = limit
        self.lang = lang
        self.cc = lang.split("-")[-1].upper() if "-" in lang else "US"

    def available(self) -> bool:
        return bool(self.queries)

    @staticmethod
    def direct_url(link: str) -> str:
        """http://www.bing.com/news/apiclick.aspx?...&url=https%3a%2f%2fpublisher... -> the publisher URL."""
        if "bing.com" in urlsplit(link).netloc:
            target = parse_qs(urlsplit(link).query).get("url", [""])[0]
            if target.lower().startswith(("http://", "https://")):
                return target
        return link

    def fetch(self, since: datetime) -> list[RawItem]:
        out = []
        with http_client() as c:
            for q, competitor in self.queries:
                try:
                    r = c.get("https://www.bing.com/news/search",
                              params={"q": q, "format": "rss", "setlang": self.lang, "cc": self.cc})
                except httpx.HTTPError:
                    continue
                if r.status_code != 200:
                    continue
                for e in feedparser.parse(r.content).entries[: self.limit]:
                    title, summary = clean(e.get("title", "")), clean(e.get("summary", ""))
                    if competitor and not _name_in(competitor, f"{title} {summary}"):
                        continue
                    url = self.direct_url(e.get("link", ""))
                    publisher = urlsplit(url).netloc.removeprefix("www.")
                    out.append(RawItem("news", url, title, summary, _parse_dt(e.get("published_parsed")),
                                       competitor, extra={"publisher": publisher}))
                time.sleep(0.5)
        return out


# ---- competitor blogs ----------------------------------------------------------------------------

class CompetitorSiteSource:
    """Finds each competitor's blog feed (RSS <link>, common paths) or falls back to its sitemap,
    then returns posts newer than the last run. Discovery results are cached for 7 days."""
    key = "competitor_site"

    def __init__(self, conn: sqlite3.Connection, competitors: list[Competitor], limit: int):
        self.conn = conn
        self.targets = [(d, c.name) for c in competitors for d in c.domains]
        self.limit = limit
        self.warnings: list[str] = []

    def available(self) -> bool:
        return bool(self.targets)

    def _host_failed(self, f: Fetcher, domain: str) -> str | None:
        return next((e for h, e in f.errors.items() if h == domain or h.endswith("." + domain)), None)

    def _discover(self, f: Fetcher, domain: str) -> tuple[str | None, str | None]:
        row = self.conn.execute("SELECT * FROM discovered_feeds WHERE domain=?", (domain,)).fetchone()
        if row and datetime.fromisoformat(row["checked_at"]) > datetime.now(timezone.utc) - timedelta(days=7):
            return row["feed_url"], row["sitemap_url"]
        base = f"https://{domain}"
        feed = sitemap = None
        home = f.get(base)
        if home is not None:
            for tag in _LINK_ALT.findall(home.text):
                if re.search(r'type=["\']application/(rss|atom)\+xml', tag, re.I) and (
                        m := re.search(r'href=["\']([^"\']+)', tag)):
                    feed = urljoin(str(home.url), m.group(1))
                    break
        if not feed:
            for path in FEED_PATHS:
                r = f.get(base + path)
                if r is not None and feedparser.parse(r.content).entries:
                    feed = base + path
                    break
        if not feed:
            for cand in (base + "/sitemap.xml", base + "/sitemap_index.xml"):
                if f.get(cand) is not None:
                    sitemap = cand
                    break
        if not feed and not sitemap and self._host_failed(f, domain):
            return None, None  # network trouble: do not cache "nothing found"
        self.conn.execute(
            "INSERT INTO discovered_feeds(domain, feed_url, sitemap_url, checked_at) VALUES(?,?,?,?) "
            "ON CONFLICT(domain) DO UPDATE SET feed_url=excluded.feed_url, sitemap_url=excluded.sitemap_url,"
            " checked_at=excluded.checked_at", (domain, feed, sitemap, now_iso()))
        return feed, sitemap

    def _from_sitemap(self, f: Fetcher, url: str, since: datetime, depth: int = 0) -> list[tuple[str, datetime | None]]:
        r = f.get(url)
        if r is None:
            return []
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError:
            return []
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        out: list[tuple[str, datetime | None]] = []
        if root.tag.endswith("sitemapindex") and depth == 0:
            subs = [e.findtext("s:loc", default="", namespaces=ns) for e in root.findall("s:sitemap", ns)]
            subs = [s for s in subs if any(h in s.lower() for h in CONTENT_HINTS)][:3] or subs[:2]
            for s in subs:
                out += self._from_sitemap(f, s, since, depth + 1)
            return out
        for e in root.findall("s:url", ns):
            loc = e.findtext("s:loc", default="", namespaces=ns)
            mod = _parse_dt(e.findtext("s:lastmod", default="", namespaces=ns))
            if not loc or not any(h in loc.lower() for h in CONTENT_HINTS):
                continue
            if mod and mod < since:
                continue
            out.append((loc, mod))
        out.sort(key=lambda x: x[1] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        return out

    def fetch(self, since: datetime) -> list[RawItem]:
        f = Fetcher()
        out: list[RawItem] = []
        try:
            for domain, name in self.targets:
                feed, sitemap = self._discover(f, domain)
                if feed and (r := f.get(feed)) is not None:
                    for e in feedparser.parse(r.content).entries[: self.limit]:
                        out.append(RawItem("competitor_blog", e.get("link", ""), strip_site_suffix(e.get("title", ""), name),
                                           e.get("summary", ""), _parse_dt(e.get("published_parsed")
                                                                           or e.get("updated_parsed")), name))
                elif not sitemap and not self._host_failed(f, domain):
                    self.warnings.append(f"{name}: no blog feed or sitemap found on {domain} - add its RSS feed manually")
                elif sitemap:
                    for loc, mod in self._from_sitemap(f, sitemap, since)[: min(self.limit, 12)]:
                        page = f.get(loc)  # titles/descriptions are not in sitemaps - one small fetch each
                        if page is None:
                            continue
                        if _is_listing(loc):
                            continue
                        published = page_published(page.text)
                        if published and published < since:
                            continue  # evergreen page re-stamped by a site rebuild, not new content
                        mod = published or mod
                        title, desc = page_meta(page.text)
                        title = strip_site_suffix(title, name) or loc.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
                        out.append(RawItem("competitor_blog", loc, title, desc, mod, name))
        finally:
            f.close()
        failed = [d for d, _ in self.targets if self._host_failed(f, d)]
        if failed and len(failed) == len(self.targets) and not out:
            raise RuntimeError(f"could not reach competitor sites: {self._host_failed(f, failed[0])}")
        return out


# ---- page change watching ------------------------------------------------------------------------

class PageWatchSource:
    """Snapshots competitor pages (pricing, product, changelog). A changed page becomes a research item
    whose snippet is the text that was added. The first visit only stores a baseline."""
    key = "page_watch"

    def __init__(self, conn: sqlite3.Connection, competitors: list[Competitor]):
        self.conn = conn
        self.pages = [(u, c.name) for c in competitors for u in c.watch_pages]
        self.warnings: list[str] = []

    def available(self) -> bool:
        return bool(self.pages)

    def fetch(self, since: datetime) -> list[RawItem]:
        f = Fetcher()
        out: list[RawItem] = []
        try:
            for url, name in self.pages:
                r = f.get(url)
                if r is None:
                    why = f.status.get(url) or f.errors.get(urlsplit(url).netloc) or "blocked by robots.txt"
                    self.warnings.append(f"{name}: watched page unavailable ({why}): {url}")
                    continue
                text = page_text(r.text)[:20000]
                h = hashlib.sha256(text.encode()).hexdigest()
                prev = self.conn.execute("SELECT * FROM page_snapshots WHERE url=?", (url,)).fetchone()
                now = now_iso()
                if prev is None:
                    self.conn.execute("INSERT INTO page_snapshots(url, competitor, content_hash, text, checked_at)"
                                      " VALUES(?,?,?,?,?)", (url, name, h, text, now))
                    continue
                if prev["content_hash"] == h:
                    self.conn.execute("UPDATE page_snapshots SET checked_at=? WHERE url=?", (now, url))
                    continue
                added = _added_text(prev["text"], text)
                self.conn.execute("UPDATE page_snapshots SET content_hash=?, text=?, checked_at=?, changed_at=?"
                                  " WHERE url=?", (h, text, now, now, url))
                if not added:
                    continue  # only removals / reordering - not worth a model's attention
                title, _ = page_meta(r.text)
                page = title or urlsplit(url).path.strip("/") or "homepage"
                sep = "&" if "?" in url else "?"
                out.append(RawItem("page_change", f"{url}{sep}mkt_change={h[:8]}", f"{name} updated: {page}",
                                   f"New on the page: {added}", datetime.now(timezone.utc), name))
        finally:
            f.close()
        return out


_LISTING_TAILS = ("blog", "news", "resources", "insights", "articles", "posts", "press", "changelog",
                  "press-releases", "press-release", "newsroom", "news-and-press", "media", "events", "webinars")


def _is_listing(url: str) -> bool:
    """Blog index / category / pagination pages are not articles."""
    path = urlsplit(url).path.rstrip("/").lower()
    last = path.rsplit("/", 1)[-1]
    return (not path or last in _LISTING_TAILS or "/page/" in path or "/category/" in path
            or "/tag/" in path or "/author/" in path)


def strip_site_suffix(title: str, name: str) -> str:
    """'Big news | Acme - AI security' -> 'Big news' (removes trailing site-name segments)."""
    t = clean(title)
    for sep in (" | ", " – ", " — ", " - "):
        if sep in t:
            head, tail = t.rsplit(sep, 1)
            if name.lower().split()[0] in tail.lower() or len(tail) < 25:
                t = head
    if t.lower() in (f"{name} blog".lower(), name.lower(), "blog"):
        return ""
    return t


def _added_text(old: str, new: str, limit: int = 600) -> str:
    split = lambda s: [x.strip() for x in re.split(r"(?<=[.!?])\s+", s) if len(x.strip()) > 3]  # noqa: E731
    added = [line[2:] for line in difflib.ndiff(split(old), split(new)) if line.startswith("+ ")]
    return " … ".join(added)[:limit]
