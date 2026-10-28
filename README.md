# Teleon marketing agent

A headless agent with no UI. Once a day it researches our market and competitors, has a cheap AI model (Claude Haiku on Amazon Bedrock) summarise the best new articles, and suggests LinkedIn and Reddit posts. It writes everything to an Excel file and, optionally, emails it. It never posts anything itself.

```text
research (free) -> article summaries (Haiku) -> suggested posts -> output/teleon-research-<date>.xlsx (+ CSV) -> email (optional)
```

A typical run takes about 5 minutes and costs under one cent of AI.

---

## Quick start (local test)

You need Python 3.11+ and an Amazon Bedrock API key with access to Claude Haiku.

### 1. Install

```powershell
# Windows (PowerShell)
cd marketing-agent
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

```bash
# Linux / macOS
cd marketing-agent
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

### 2. Configure

```powershell
cd marketing-agent
.\.venv\Scripts\python.exe -m mktagent init     # creates .env, config/config.yaml, config/brand.yaml, data/, output/
```

Open `.env` and set `AWS_BEARER_TOKEN_BEDROCK=<your Bedrock API key>`. Leave everything else as it is. Email stays off until you enable it.

### 3. Check

```powershell
cd marketing-agent
.\.venv\Scripts\python.exe -m mktagent doctor
```

Lines should say `OK`. A `WARN` is fine: email off, or no scheduled task yet.

### 4. Run

```powershell
cd marketing-agent
.\.venv\Scripts\python.exe -m mktagent run --no-email
```

The results go to the `output/` folder:

| File | Contents |
|---|---|
| `teleon-research-<date>.xlsx` | **Articles** (date, source, competitor, title, summary, why it matters, topic, link) · **Posts** (platform, where to post, text, hashtags, Claude image prompt, checks) · **Research** (topics, competitor moves, facts) |
| `articles-<date>.csv` | The Articles sheet as CSV |
| `posts-<date>.csv` | The Posts sheet as CSV |

> Each article is processed only once. Running again right away gives `"status": "nothing_new"` and no new file. That's normal: new articles appear over the day.
> To try everything without a key or any cost: `python -m mktagent run --offline` (sample data and a fake AI).

On Linux/macOS, use `.venv/bin/python -m mktagent ...` instead of `.\.venv\Scripts\python.exe -m mktagent ...`.

---

## Commands

| Command | What it does |
|---|---|
| `run` | One full run: research, summaries, posts, Excel/CSV, then email if enabled. `--no-email` skips the email, `--offline` uses sample data and a fake AI |
| `research` | Research only (free, no AI). Shows what was found per source, which helps when tuning keywords |
| `status` | Last run, AI spend today and this month, latest file, email on or off |
| `doctor` | Health check: config, Bedrock key, internet, output folder, email, scheduled task |
| `daemon` | Stays running and does one run every day at `schedule.daily_time` (used by Docker) |
| `email-test` / `send-email` | Send a test email / send the newest spreadsheet again |
| `nightly-time HH:MM` | Windows only: change the time of the scheduled task |
| `recover [--unlock]` | Close runs interrupted by a crash or power cut |
| `backup` | Snapshot the database and config into `data/backups/` |

---

## Configuration

| File | What to change there |
|---|---|
| `.env` | **Secrets only**: `AWS_BEARER_TOKEN_BEDROCK`, later `SMTP_*` and `EMAIL_TO`, and the optional research keys `BRAVE_API_KEY` and `REDDIT_*`. Never commit it |
| `config/config.yaml` | Topics (`research.keywords`), competitors, RSS feeds, how many articles to summarise (`summaries.max_articles`), posts per run (`platforms.*.posts_per_run`, where `0` means summaries only), AI budget, `email`, `schedule.daily_time`, `timezone` |
| `config/brand.yaml` | Brand description, tone, do's and don'ts, banned phrases, approved claims |

`config/*.yaml` are local copies of `config/*.example.yaml`, which hold Teleon's defaults and are tracked in git. Change the example files when the change should apply to everyone.

### Enabling the email (later)

1. In `.env`, set:
   - `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USER`, `SMTP_PASSWORD`
   - optionally `SMTP_FROM`
   - `EMAIL_TO=a@teleon.ai,b@teleon.ai`

   `.env.example` has examples for Microsoft 365, Google and Amazon SES.
2. In `config/config.yaml`, set `email: enabled: true`.
3. Run `python -m mktagent email-test`.

---

## Running in the background

| Where | How | Guide |
|---|---|---|
| Linux VM, Docker | `docker compose up -d --build` | [docs/DEPLOY-VM.md](docs/DEPLOY-VM.md) |
| Linux VM, systemd | `sudo bash scripts/linux/install.sh 02:00` | [docs/DEPLOY-VM.md](docs/DEPLOY-VM.md) |
| Windows | `powershell -ExecutionPolicy Bypass -File scripts\windows\setup.ps1` | [docs/INSTALL-WINDOWS.md](docs/INSTALL-WINDOWS.md) |

[docs/USER-GUIDE.md](docs/USER-GUIDE.md) explains how to read the spreadsheet and use the posts.

---

## Development

```powershell
cd marketing-agent
.\.venv\Scripts\python.exe -m pytest -q
```

The tests are offline: they use a fake AI and fetch no pages.

```text
src/mktagent/
  cli.py                 commands
  pipeline.py            one run: research -> summaries -> posts -> export -> email
  research/              sources (Bing/Google News, competitor blogs, watched pages, HN, RSS, Reddit, Brave),
                         ranking + de-duplication, summarize.py (article summaries)
  llm/                   Bedrock client (cache, budget caps), prompts, offline stub
  planning/              analysis, suggested posts, Claude image prompts, content checks
  export.py  mailer.py   Excel/CSV writer, SMTP email
  daemon.py              built-in daily scheduler (Docker)
  doctor.py  wintasks.py  notify.py  backup.py  ops.py
config/                  *.example.yaml = Teleon defaults
scripts/windows  scripts/linux  Dockerfile  docker-compose.yml
```

### Safety by design

- Research is plain code: pages are fetched politely (robots.txt respected, responses size-capped and paced), and only top-ranked items reach the model.
- The model is told to use only the text it was given. Checks flag numbers or quotes that aren't in a source.
- Article text is treated as untrusted. It is HTML-escaped in the email and can't become a formula in Excel.
- Secrets live only in `.env` and are redacted from logs and errors.
- Daily and monthly AI budget caps stop a run if they are reached.
