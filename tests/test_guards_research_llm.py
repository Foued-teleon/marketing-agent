from datetime import datetime, timezone

from mktagent.config import Brand, PlatformCfg
from mktagent.llm.client import LLM
from mktagent.llm.stub import StubBackend
from mktagent.pipeline import run_nightly
from mktagent.planning.guards import check_post
from mktagent.research.sources.base import RawItem
from mktagent.research.sources.mock import MockSource
from mktagent.research.textutil import canonical_url


def codes(flags):
    return {f["code"] for f in flags}


BRAND = Brand(name="Teleon", banned_phrases=["revolutionary"], claims_allowlist=[])
CFG = PlatformCfg(max_chars=300, max_hashtags=2)
SRC = {1: {"title": "Survey", "snippet": "62% of teams lack agent audit logs", "url_canonical": "https://ex.org/s"}}


def test_number_backed_by_cited_source_is_ok():
    post = {"platform": "linkedin", "title": "", "body": "62% of teams lack agent audit logs.", "source_ids": [1]}
    assert "unsupported_number" not in codes(check_post(post, SRC, BRAND, CFG, []))


def test_invented_number_quote_and_testimonial_block():
    post = {"platform": "linkedin", "title": "",
            "body": 'Our customers say "Teleon saved us weeks of compliance work" - 90% fewer incidents.',
            "source_ids": [1]}
    c = codes(check_post(post, SRC, BRAND, CFG, []))
    assert {"unsupported_number", "unsupported_quote", "testimonial"} <= c


def test_pii_length_hashtags_banned():
    post = {"platform": "linkedin", "title": "", "body": "Mail jane.doe@corp.com, revolutionary! #a #b #c " + "x" * 300,
            "hashtags": [], "source_ids": []}
    assert {"pii", "too_long", "too_many_hashtags", "banned_phrase", "no_sources"} <= codes(
        check_post(post, {}, BRAND, CFG, []))


def test_canonical_url_strips_tracking():
    assert canonical_url("https://WWW.Ex.org/a/?utm_source=x&id=2#frag") == "https://ex.org/a?id=2"


class ListSource:
    key = "list"

    def __init__(self, items):
        self.items = items

    def available(self):
        return True

    def fetch(self, since):
        return self.items


def test_nightly_processes_only_new_content_and_caches(conn, settings):
    stub = StubBackend()
    llm = LLM(settings, conn, backend=stub)
    r1 = run_nightly(conn, settings, sources=[MockSource()], llm=llm)
    assert r1["status"] == "ok" and r1["posts"]
    calls_after_first = len(stub.calls)
    assert calls_after_first == 3  # one summary batch + one analyze + one plan call

    r2 = run_nightly(conn, settings, sources=[MockSource()], llm=llm)  # same items again
    assert r2["status"] == "nothing_new"
    assert len(stub.calls) == calls_after_first  # zero tokens spent


def test_duplicate_stories_are_collapsed_before_the_model(conn, settings):
    now = datetime.now(timezone.utc)
    dup = [RawItem("web", f"https://site{i}.org/story", "EU AI Act obligations start applying for GPAI providers",
                   "New transparency obligations for general-purpose AI providers under the EU AI Act.", now)
           for i in range(4)]
    stub = StubBackend()
    run_nightly(conn, settings, sources=[ListSource(dup)], llm=LLM(settings, conn, backend=stub))
    assert stub.calls[0]["user"].count('"id"') == 1  # summaries: one article
    assert stub.calls[1]["user"].count("EU AI Act obligations") == 1  # analysis


def test_prompt_contains_snippets_not_full_articles(conn, settings):
    long_text = "word " * 5000
    item = RawItem("web", "https://ex.org/long", "Long article on agent governance", long_text,
                   datetime.now(timezone.utc))
    stub = StubBackend()
    run_nightly(conn, settings, sources=[ListSource([item])], llm=LLM(settings, conn, backend=stub))
    assert len(stub.calls[0]["user"]) < settings.summaries.article_chars + 300  # summary: capped text
    assert len(stub.calls[1]["user"]) < 1000  # analysis: snippets only


def test_budget_guard_aborts_run(conn, settings):
    settings.budget.daily_usd = 0.0
    r = run_nightly(conn, settings, sources=[MockSource()], llm=LLM(settings, conn, backend=StubBackend()))
    assert r["status"] == "budget_exceeded"
    assert conn.execute("SELECT status FROM runs WHERE id=?", (r["run_id"],)).fetchone()["status"] == "aborted"


def test_llm_cache_hit_costs_nothing(conn, settings):
    stub = StubBackend()
    llm = LLM(settings, conn, backend=stub)
    schema = {"type": "object", "properties": {"topics": {"type": "array"}}}
    llm.json_call("analyze", "sys", "[1] (web) t - s", schema)
    llm.json_call("analyze", "sys", "[1] (web) t - s", schema)
    assert len(stub.calls) == 1
    cached = conn.execute("SELECT cached, cost_usd FROM llm_usage ORDER BY id DESC LIMIT 1").fetchone()
    assert cached["cached"] == 1 and cached["cost_usd"] == 0


def test_large_model_only_when_configured(settings):
    assert settings.llm.model_for("plan") == settings.llm.default_model
    settings.llm.large_model = "anthropic.claude-sonnet-5-5"
    assert settings.llm.model_for("plan") == settings.llm.default_model
    settings.llm.use_large_for = ["plan"]
    assert settings.llm.model_for("plan") == "anthropic.claude-sonnet-5-5"
