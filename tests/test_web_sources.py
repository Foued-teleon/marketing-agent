from datetime import datetime, timedelta, timezone

import httpx
import pytest

from mktagent.config import Competitor
from mktagent.research import collect as col
from mktagent.research.sources import web
from mktagent.research.sources.base import RawItem

NOW = datetime.now(timezone.utc)
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Acme blog</title>
<item><title>Acme launches agent policy engine</title><link>https://acme.ai/blog/policy-engine</link>
<description>Acme announced a policy engine for AI agents.</description><pubDate>{d}</pubDate></item>
</channel></rss>""".format(d=NOW.strftime("%a, %d %b %Y %H:%M:%S GMT"))
NEWS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Acme fined under the EU AI Act - Reuters</title><link>https://news.google.com/rss/articles/abc</link>
<source url="https://reuters.com">Reuters</source><description>Regulators start enforcing.</description>
<pubDate>{d}</pubDate></item>
<item><title>Robot startup acmetech raises funds - Daily</title><link>https://news.google.com/rss/articles/def</link>
<source url="https://daily.example">Daily</source><description>Unrelated robot story.</description>
<pubDate>{d}</pubDate></item></channel></rss>""".format(d=NOW.strftime("%a, %d %b %Y %H:%M:%S GMT"))


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(web.time, "sleep", lambda _: None)


def serve(monkeypatch, routes: dict[str, tuple[int, str]]):
    seen = []

    def handler(req: httpx.Request):
        key = f"{req.url.host}{req.url.path}"
        seen.append(key)
        status, body = routes.get(key, (404, ""))
        return httpx.Response(status, text=body)

    client = lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)  # noqa: E731
    monkeypatch.setattr(web, "http_client", client)
    return seen


def test_google_news_strips_publisher_and_tags_competitor(monkeypatch):
    serve(monkeypatch, {"news.google.com/rss/search": (200, NEWS)})
    monkeypatch.setattr(web.time, "sleep", lambda _: None)
    items = web.GoogleNewsSource([], [Competitor(name="Acme")], 10).fetch(NOW - timedelta(days=1))
    assert [i.title for i in items] == ["Acme fined under the EU AI Act"]  # loose name match dropped
    assert items[0].competitor == "Acme" and items[0].text.startswith("Reuters:")


def test_listing_pages_and_site_suffix():
    assert web._is_listing("https://acme.ai/blog") and web._is_listing("https://acme.ai/blog/page/2")
    assert not web._is_listing("https://acme.ai/blog/policy-engine")
    assert web.strip_site_suffix("Policy engines explained | Acme - AI Security", "Acme") == "Policy engines explained"
    assert web.strip_site_suffix("Acme Blog", "Acme") == ""


def test_stemming_matches_plurals():
    assert col.relevance("Runtime security for AI agents", "", None, ["AI agent security"]) == 2.0


def test_competitor_feed_discovered_from_homepage_and_cached(monkeypatch, conn):
    home = '<html><head><link rel="alternate" type="application/rss+xml" href="/blog/rss.xml"></head></html>'
    seen = serve(monkeypatch, {"acme.ai/": (200, home), "acme.ai/blog/rss.xml": (200, RSS)})
    src = web.CompetitorSiteSource(conn, [Competitor(name="Acme", domains=["acme.ai"])], 10)
    items = src.fetch(NOW - timedelta(days=1))
    assert [i.title for i in items] == ["Acme launches agent policy engine"]
    assert items[0].competitor == "Acme" and items[0].source == "competitor_blog"
    seen.clear()
    src.fetch(NOW - timedelta(days=1))
    assert "acme.ai/" not in seen  # discovery cached: only the feed itself is fetched again


def test_competitor_sitemap_fallback_filters_old_and_non_content(monkeypatch, conn):
    old = (NOW - timedelta(days=30)).date().isoformat()
    sitemap = f"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://acme.ai/blog/new-post</loc><lastmod>{NOW.date().isoformat()}</lastmod></url>
      <url><loc>https://acme.ai/blog/old-post</loc><lastmod>{old}</lastmod></url>
      <url><loc>https://acme.ai/careers</loc><lastmod>{NOW.date().isoformat()}</lastmod></url></urlset>"""
    page = '<html><head><title>Acme ships audit trails</title><meta name="description" content="Audit for agents"></head></html>'
    serve(monkeypatch, {"acme.ai/": (200, "<html></html>"), "acme.ai/sitemap.xml": (200, sitemap),
                        "acme.ai/blog/new-post": (200, page)})
    items = web.CompetitorSiteSource(conn, [Competitor(name="Acme", domains=["acme.ai"])], 10).fetch(
        NOW - timedelta(days=2))
    assert [(i.title, i.text) for i in items] == [("Acme ships audit trails", "Audit for agents")]


def test_sitemap_page_with_old_publish_date_is_skipped(monkeypatch, conn):
    sitemap = f"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://acme.ai/blog/evergreen</loc><lastmod>{NOW.date().isoformat()}</lastmod></url>
      <url><loc>https://acme.ai/blog/fresh</loc><lastmod>{NOW.date().isoformat()}</lastmod></url></urlset>"""
    old = '<html><head><title>What is AI?</title><meta property="article:published_time" content="2023-01-05T10:00:00Z"></head></html>'
    fresh = ('<html><head><title>Fresh take</title><script type="application/ld+json">{"datePublished": "'
             + NOW.isoformat() + '"}</script></head></html>')
    serve(monkeypatch, {"acme.ai/": (200, "<html></html>"), "acme.ai/sitemap.xml": (200, sitemap),
                        "acme.ai/blog/evergreen": (200, old), "acme.ai/blog/fresh": (200, fresh)})
    items = web.CompetitorSiteSource(conn, [Competitor(name="Acme", domains=["acme.ai"])], 10).fetch(
        NOW - timedelta(days=7))
    assert [i.title for i in items] == ["Fresh take"]


def test_robots_txt_is_respected(monkeypatch, conn):
    seen = serve(monkeypatch, {"acme.ai/robots.txt": (200, "User-agent: *\nDisallow: /"),
                               "acme.ai/": (200, "<html></html>")})
    items = web.CompetitorSiteSource(conn, [Competitor(name="Acme", domains=["acme.ai"])], 10).fetch(NOW)
    assert items == [] and seen == ["acme.ai/robots.txt"]


def test_page_watch_reports_only_additions(monkeypatch, conn):
    v1 = "<html><title>Pricing</title><body><p>Starter plan. Team plan.</p></body></html>"
    v2 = "<html><title>Pricing</title><body><p>Starter plan. Team plan. New Enterprise plan with SSO.</p></body></html>"
    routes = {"acme.ai/pricing": (200, v1)}
    serve(monkeypatch, routes)
    src = web.PageWatchSource(conn, [Competitor(name="Acme", watch_pages=["https://acme.ai/pricing"])])
    assert src.fetch(NOW) == []          # baseline only
    assert src.fetch(NOW) == []          # unchanged
    routes["acme.ai/pricing"] = (200, v2)
    items = src.fetch(NOW)
    assert len(items) == 1 and "Enterprise plan with SSO" in items[0].text
    assert items[0].title == "Acme updated: Pricing" and items[0].source == "page_change"


def test_dead_watched_page_is_reported(monkeypatch, conn):
    serve(monkeypatch, {})
    src = web.PageWatchSource(conn, [Competitor(name="Acme", watch_pages=["https://acme.ai/pricing"])])
    assert src.fetch(NOW) == [] and "HTTP 404" in src.warnings[0]


class ListSource:
    key = "list"

    def __init__(self, items):
        self.items = items

    def available(self):
        return True

    def fetch(self, since):
        return self.items


def test_exclude_keywords_and_min_relevance(conn, settings):
    settings.research.keywords = ["AI governance"]
    settings.research.exclude_keywords = ["crypto"]
    settings.research.min_relevance = 1.0
    items = [RawItem("web", "https://a.org/1", "AI governance checklist", "steps", NOW),
             RawItem("web", "https://a.org/2", "AI governance and crypto tokens", "x", NOW),
             RawItem("web", "https://a.org/3", "Football results", "weekend scores", NOW)]
    ids = col.collect(conn, settings, None, [ListSource(items)])
    assert len(ids) == 2  # the crypto item was excluded before storage
    top = col.top_items(conn, ids, 10, min_relevance=settings.research.min_relevance)
    assert [t["title"] for t in top] == ["AI governance checklist"]


@pytest.mark.parametrize("title,expected", [("AI governance", 2.0), ("about governance", 0.15)])
def test_relevance_scale(title, expected):
    assert col.relevance(title, "", None, ["AI governance"]) == expected
