"""Configuration: YAML files for behaviour, environment variables for secrets and switches."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class Competitor(BaseModel):
    name: str
    domains: list[str] = []
    rss: list[str] = []
    linkedin_slug: str | None = None
    watch_pages: list[str] = []          # pricing / product / changelog pages; changes become research items


class Research(BaseModel):
    lookback_days: int = 7
    competitor_lookback_days: int = 30   # competitors post weekly-monthly: look further back for their blogs
    max_items_per_source: int = 20
    top_k: int = 25
    snippet_chars: int = 300
    keywords: list[str] = []
    linkedin_keywords: list[str] = []
    rss_feeds: list[str] = []
    hackernews_queries: list[str] = []
    subreddits: list[str] = []
    competitors: list[Competitor] = []
    google_news: bool = True             # Google News RSS for every keyword and competitor name
    bing_news: bool = True               # Bing News RSS: links to the publisher, so articles can be summarised
    discover_competitor_feeds: bool = True   # find blog RSS / sitemap on competitor domains automatically
    exclude_keywords: list[str] = []     # items mentioning any of these are dropped before ranking
    min_relevance: float = 1.0           # 0 = keep all, 1 = must mention a keyword (or a competitor), 2 = keyword in title
    news_language: str = "en-US"         # news edition, e.g. en-US, en-GB, fr-FR


class Summaries(BaseModel):
    enabled: bool = True
    max_articles: int = 25               # the best-ranked new articles summarised per run
    article_chars: int = 1500            # article text sent to the model per article
    batch_size: int = 8                  # articles per AI call


class Price(BaseModel):
    input: float
    output: float


class LLM(BaseModel):
    provider: str = "bedrock"
    region: str = "us-east-1"
    bedrock_api: str = "runtime"        # runtime (classic, inference profiles) | mantle
    default_model: str = "us.anthropic.claude-haiku-5-5"
    large_model: str | None = None
    use_large_for: list[str] = []
    effort: str = "low"
    max_tokens: dict[str, int] = Field(default_factory=lambda: {"summarize": 2500, "analyze": 2500, "plan": 4000})
    prices_per_mtok: dict[str, Price] = {}

    def model_for(self, step: str) -> str:
        if self.large_model and step in self.use_large_for:
            return self.large_model
        return self.default_model


class Budget(BaseModel):
    daily_usd: float = 0.50
    monthly_usd: float = 10.0


class Planning(BaseModel):
    recent_posts_context: int = 10               # titles of recent posts sent so topics are not repeated
    near_duplicate_similarity: float = 0.6       # a post this similar to a recent one is flagged


class PlatformCfg(BaseModel):
    enabled: bool = True
    posts_per_run: int = 2                       # posts written for this platform each night
    targets: list[str] = []                      # Reddit: subreddits to suggest
    max_chars: int = 3000
    max_hashtags: int = 5


class Email(BaseModel):
    enabled: bool = False
    to: list[str] = []                           # recipients; EMAIL_TO in .env (comma-separated) overrides
    subject: str = "Teleon market research - {date}"
    send_when_empty: bool = False                # also send a short "nothing new today" email
    notify_errors: bool = True                   # email the recipients when a run fails


class Schedule(BaseModel):
    daily_time: str = "02:00"                    # used by `mktagent daemon` (Docker / VM), local timezone


class Brand(BaseModel):
    name: str = "Our company"
    one_liner: str = ""
    website: str = ""                            # our own domain: links to it never need a citation
    audiences: list[str] = []
    voice: list[str] = []
    do: list[str] = []
    dont: list[str] = []
    banned_phrases: list[str] = []
    claims_allowlist: list[str] = []
    community_rules: dict[str, list[str]] = {}


class Settings(BaseModel):
    data_dir: Path = Path("./data")
    output_dir: Path = Path("./output")          # where the spreadsheets are written
    timezone: str = "UTC"
    schedule: Schedule = Schedule()
    research: Research = Research()
    summaries: Summaries = Summaries()
    email: Email = Email()
    llm: LLM = LLM()
    budget: Budget = Budget()
    planning: Planning = Planning()
    platforms: dict[str, PlatformCfg] = {}
    brand: Brand = Brand()

    @property
    def db_path(self) -> Path:
        return self.data_dir / "agent.db"


def load_dotenv(path: str | Path = ".env") -> None:
    """Minimal .env loader; never overrides variables already set in the environment."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8-sig").splitlines():  # tolerate a BOM from Windows editors
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        if v:  # empty placeholders must not shadow real credentials (e.g. AWS_PROFILE="")
            os.environ.setdefault(k.strip(), v)


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_settings(config_path: str | None = None, brand_path: str | None = None) -> Settings:
    load_dotenv()
    cfg_p = Path(config_path or os.getenv("MKT_CONFIG") or "config/config.yaml")
    if not cfg_p.exists():
        cfg_p = Path("config/config.example.yaml")
    brand_p = Path(brand_path or os.getenv("MKT_BRAND") or "config/brand.yaml")
    if not brand_p.exists():
        brand_p = Path("config/brand.example.yaml")

    raw = _read_yaml(cfg_p)
    raw["brand"] = _read_yaml(brand_p)
    s = Settings.model_validate(raw)

    # Environment overrides (switches and non-secret routing only).
    if os.getenv("MKT_LLM"):
        s.llm.provider = os.environ["MKT_LLM"]
    if os.getenv("AWS_REGION"):
        s.llm.region = os.environ["AWS_REGION"]
    if os.getenv("BEDROCK_MODEL_ID"):
        s.llm.default_model = os.environ["BEDROCK_MODEL_ID"]
    if os.getenv("MKT_DATA_DIR"):
        s.data_dir = Path(os.environ["MKT_DATA_DIR"])
    if os.getenv("EMAIL_TO"):
        s.email.to = [x.strip() for x in os.environ["EMAIL_TO"].split(",") if x.strip()]
    if os.getenv("MKT_OUTPUT_DIR"):
        s.output_dir = Path(os.environ["MKT_OUTPUT_DIR"])
    s.data_dir.mkdir(parents=True, exist_ok=True)
    return s


SECRET_ENV_KEYS = (
    "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_BEARER_TOKEN_BEDROCK", "BRAVE_API_KEY", "REDDIT_CLIENT_SECRET",
    "REDDIT_PASSWORD", "SMTP_PASSWORD",
)


def redact(text: str) -> str:
    """Strip any configured secret values from text before it is logged or stored."""
    for k in SECRET_ENV_KEYS:
        v = os.getenv(k)
        if v and len(v) >= 6:
            text = text.replace(v, f"<{k}>")
    return text
