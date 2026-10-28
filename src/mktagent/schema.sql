-- Marketing agent schema. Applied idempotently on startup.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,                 -- nightly | research
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status TEXT NOT NULL DEFAULT 'running', -- running | ok | error | aborted
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL NOT NULL DEFAULT 0,
  error TEXT
);

CREATE TABLE IF NOT EXISTS source_state (
  source_key TEXT PRIMARY KEY,
  last_seen_at TEXT
);

CREATE TABLE IF NOT EXISTS research_items (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  url_canonical TEXT NOT NULL UNIQUE,
  content_hash TEXT NOT NULL UNIQUE,
  simhash TEXT NOT NULL,
  title TEXT NOT NULL,
  snippet TEXT NOT NULL,
  competitor TEXT,
  published_at TEXT,
  score REAL NOT NULL DEFAULT 0,
  relevance REAL NOT NULL DEFAULT 0,
  fetched_run_id INTEGER REFERENCES runs(id),
  fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS page_snapshots (
  url TEXT PRIMARY KEY,
  competitor TEXT,
  content_hash TEXT NOT NULL,
  text TEXT NOT NULL,
  checked_at TEXT NOT NULL,
  changed_at TEXT
);

CREATE TABLE IF NOT EXISTS discovered_feeds (
  domain TEXT PRIMARY KEY,
  feed_url TEXT,                      -- NULL = none found (use sitemap)
  sitemap_url TEXT,
  checked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS analyses (
  id INTEGER PRIMARY KEY,
  input_hash TEXT NOT NULL UNIQUE,
  model TEXT NOT NULL,
  insights_json TEXT NOT NULL,
  item_ids_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

-- One AI summary per research item (written once, reused by later runs and resends).
CREATE TABLE IF NOT EXISTS article_summaries (
  item_id INTEGER PRIMARY KEY REFERENCES research_items(id),
  summary TEXT NOT NULL,
  why_it_matters TEXT NOT NULL DEFAULT '',
  topic TEXT NOT NULL DEFAULT '',
  based_on TEXT NOT NULL DEFAULT 'article',   -- article (page text was read) | snippet (headline + feed text)
  model TEXT NOT NULL,
  run_id INTEGER REFERENCES runs(id),
  created_at TEXT NOT NULL
);

-- One row per post written into a spreadsheet. Used to avoid repeating topics and near-duplicates.
CREATE TABLE IF NOT EXISTS generated_posts (
  id INTEGER PRIMARY KEY,
  run_id INTEGER REFERENCES runs(id),
  platform TEXT NOT NULL,
  target TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL,
  hashtags_json TEXT NOT NULL DEFAULT '[]',
  image_prompt TEXT NOT NULL DEFAULT '',
  rationale TEXT NOT NULL DEFAULT '',
  source_ids_json TEXT NOT NULL DEFAULT '[]',
  flags_json TEXT NOT NULL DEFAULT '[]',
  file TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_cache (
  prompt_hash TEXT PRIMARY KEY,
  model TEXT NOT NULL,
  response_json TEXT NOT NULL,
  tokens_in INTEGER NOT NULL,
  tokens_out INTEGER NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_usage (
  id INTEGER PRIMARY KEY,
  run_id INTEGER REFERENCES runs(id),
  step TEXT NOT NULL,
  model TEXT NOT NULL,
  tokens_in INTEGER NOT NULL,
  tokens_out INTEGER NOT NULL,
  cost_usd REAL NOT NULL,
  cached INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  entity TEXT NOT NULL DEFAULT '',
  entity_id TEXT NOT NULL DEFAULT '',
  details_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TRIGGER IF NOT EXISTS audit_log_no_update
BEFORE UPDATE ON audit_log BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
BEFORE DELETE ON audit_log BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
