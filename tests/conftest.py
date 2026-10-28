import pytest

from mktagent.config import Brand, PlatformCfg, Settings
from mktagent.db import connect


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.setenv("MKT_NOTIFY", "off")
    monkeypatch.setenv("MKT_WINTASKS", "off")  # never touch the real Windows scheduled task
    for k in ("EMAIL_TO", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_PORT", "SMTP_SECURITY"):
        monkeypatch.delenv(k, raising=False)


class NoFetch:
    """Stands in for the polite fetcher used by the summaries: no page can be read."""
    page = None

    def get(self, url):
        return self.page

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _no_article_fetching(monkeypatch):
    """Summaries in tests use the feed text: never fetch real article pages."""
    from mktagent.research import summarize
    monkeypatch.setattr(summarize, "Fetcher", NoFetch)


@pytest.fixture
def settings(tmp_path):
    s = Settings(
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
        timezone="UTC",
        platforms={
            "linkedin": PlatformCfg(posts_per_run=2, max_chars=500, max_hashtags=3),
            "reddit": PlatformCfg(posts_per_run=1, targets=["r/test"], max_chars=10000, max_hashtags=0),
        },
        brand=Brand(name="Teleon", banned_phrases=["game-changer"],
                    claims_allowlist=["Teleon provides audit trails for AI agent actions"]),
    )
    s.data_dir.mkdir(parents=True)
    s.llm.provider = "stub"
    s.research.google_news = False
    s.research.min_relevance = 0.0  # tests use keyword-less sample items
    return s


@pytest.fixture
def conn(settings):
    return connect(settings.db_path)
