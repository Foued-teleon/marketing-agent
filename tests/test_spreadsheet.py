import csv
import importlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook

from mktagent import notify, ops
from mktagent.backup import backup
from mktagent.cli import main
from mktagent.export import ARTICLE_COLUMNS, COLUMNS
from mktagent.llm.client import LLM
from mktagent.llm.stub import StubBackend
from mktagent.pipeline import run_nightly
from mktagent.research.sources.mock import MockSource


def _run(conn, settings, sources=None, stub=None):
    return run_nightly(conn, settings, sources=[MockSource()] if sources is None else sources,
                       llm=LLM(settings, conn, backend=stub or StubBackend()))


def _sheet(path, name):
    ws = load_workbook(path)[name]
    head = [c.value for c in ws[1]]
    return [dict(zip(head, [c.value for c in r])) for r in ws.iter_rows(min_row=2)]


# ---- spreadsheet ---------------------------------------------------------------------------------

def test_run_writes_articles_and_posts(conn, settings):
    r = _run(conn, settings)
    assert r["status"] == "ok" and r["articles"] == 5 and r["posts"] == 3
    assert load_workbook(r["file"]).sheetnames == ["Articles", "Posts", "Research"]

    arts = _sheet(r["file"], "Articles")
    assert len(arts) == 5 and all(a["Summary"] and a["Link"].startswith("http") for a in arts)
    assert all(a["Summary based on"] == "headline only" for a in arts)  # pages are not fetched in tests

    posts = _sheet(r["file"], "Posts")
    assert [x["Platform"] for x in posts] == ["LinkedIn", "LinkedIn", "Reddit"]  # posts_per_run per platform
    assert all(x["Claude image prompt"].startswith("Create a downloadable PNG image") for x in posts)
    assert posts[0]["Where to post"] == "company page" and posts[2]["Where to post"] == "r/test"

    names = sorted(p.name.split("-2")[0] for p in settings.output_dir.iterdir())
    assert names == ["articles", "posts", "teleon-research"]
    with open(next(settings.output_dir.glob("articles-*.csv")), encoding="utf-8-sig", newline="") as f:
        lines = list(csv.reader(f))
    assert lines[0] == [h for h, _ in ARTICLE_COLUMNS] and len(lines) == 6
    with open(next(settings.output_dir.glob("posts-*.csv")), encoding="utf-8-sig", newline="") as f:
        assert next(csv.reader(f)) == [h for h, _ in COLUMNS]


def test_summaries_only_when_posts_are_switched_off(conn, settings):
    for p in settings.platforms.values():
        p.posts_per_run = 0
    stub = StubBackend()
    r = _run(conn, settings, stub=stub)
    assert r["articles"] == 5 and r["posts"] == 0
    assert len(stub.calls) == 1  # the summaries only: no analysis, no post writing
    assert _sheet(r["file"], "Posts") == []


def test_article_is_summarised_once_and_from_its_page(conn, settings, monkeypatch):
    from mktagent.research import summarize as summ  # its Fetcher is conftest's NoFetch

    class Page:
        headers = {"content-type": "text/html"}
        text = "<html><nav>Menu</nav>" + "<p>" + "Regulators now ask what AI agents actually did. " * 12 + "</p></html>"

    monkeypatch.setattr(summ.Fetcher, "page", Page())
    stub = StubBackend()
    _run(conn, settings, stub=stub)
    sent = json.loads(stub.calls[0]["user"])
    assert "Regulators now ask" in sent[0]["text"] and "Menu" not in sent[0]["text"]
    assert len(sent[0]["text"]) <= settings.summaries.article_chars
    assert {r["based_on"] for r in conn.execute("SELECT based_on FROM article_summaries")} == {"article"}

    from mktagent.research.summarize import summarize
    items = [dict(r) for r in conn.execute("SELECT * FROM research_items")]
    before = len(stub.calls)
    again = summarize(conn, settings, LLM(settings, conn, backend=stub), None, items)
    assert len(again) == 5 and len(stub.calls) == before  # stored summaries are reused, no new AI call


def test_posts_are_remembered_and_nothing_new_makes_no_file(conn, settings):
    _run(conn, settings)
    assert conn.execute("SELECT COUNT(*) n FROM generated_posts WHERE file LIKE 'teleon-research-%'"
                        ).fetchone()["n"] == 3
    assert _run(conn, settings)["status"] == "nothing_new"
    assert len(list(settings.output_dir.glob("*.xlsx"))) == 1


def test_checks_column_flags_what_to_fix(conn, settings):
    settings.brand.banned_phrases = ["practical"]  # the stub always writes "a practical take"
    rows = _sheet(_run(conn, settings)["file"], "Posts")
    assert all(x["Checks"].startswith("FIX: banned phrase") for x in rows)


def test_cells_cannot_become_excel_formulas():
    from mktagent.export import _excel_safe
    assert _excel_safe("=HYPERLINK(\"x\")") == "'=HYPERLINK(\"x\")"
    assert _excel_safe("normal") == "normal"


def test_no_auto_posting_code_left():
    for mod in ("mktagent.publishing", "mktagent.review", "mktagent.livetest", "mktagent.linkedin_auth"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(mod)


# ---- email ---------------------------------------------------------------------------------------

class FakeSMTP:
    sent: list = []
    fail = False

    def __init__(self, host, port, timeout=30, **kw):
        self.host, self.port = host, port

    def starttls(self, context=None):
        self.tls = True

    def login(self, user, password):
        if FakeSMTP.fail:
            import smtplib
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def smtp(monkeypatch, settings):
    import smtplib
    FakeSMTP.sent, FakeSMTP.fail = [], False
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_USER", "agent@teleon.test")
    monkeypatch.setenv("SMTP_PASSWORD", "app-password-123")
    settings.email.enabled = True
    settings.email.to = ["meriem@teleon.test", "lead@teleon.test"]
    return FakeSMTP


def test_run_emails_the_spreadsheet(conn, settings, smtp):
    r = _run(conn, settings)
    assert r["email"] == "sent" and len(smtp.sent) == 1
    msg = smtp.sent[0]
    assert msg["To"] == "meriem@teleon.test, lead@teleon.test" and msg["From"] == "agent@teleon.test"
    att = [p for p in msg.iter_attachments()]
    assert [a.get_filename() for a in att] == [r["file"].replace("\\", "/").rsplit("/", 1)[-1]]
    html = msg.get_body(("html",)).get_content()
    assert "5</b> new articles summarised" in html and "Summary of:" in html


def test_email_escapes_research_text_and_subject(settings, smtp):
    from mktagent import mailer
    settings.email.subject = "Research {date}\r\nBcc: evil@x.test"
    art = {"title": "<script>alert(1)</script>", "url_canonical": "https://ex.org/a\"onmouseover=x",
           "source": "news", "summary": "<b>bold</b>", "why_it_matters": ""}
    subject, html, _ = mailer.digest(settings, [art], [], "f.xlsx")
    assert "<script>" not in html and "&lt;script&gt;" in html and '"onmouseover' not in html
    mailer.send(settings, subject, html, "t")
    assert "\n" not in smtp.sent[0]["Subject"] and smtp.sent[0]["Bcc"] is None


def test_failed_email_keeps_the_file_and_can_be_resent(conn, settings, smtp, monkeypatch, capsys):
    smtp.fail = True
    r = _run(conn, settings)
    assert r["status"] == "ok" and r["email"].startswith("failed") and "app-password-123" not in r["email"]
    assert list(settings.output_dir.glob("*.xlsx"))
    smtp.fail = False
    from mktagent import cli
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    main(["send-email"])
    assert "sent teleon-research-" in capsys.readouterr().out
    assert len(smtp.sent) == 1 and "5</b> new articles" in smtp.sent[0].get_body(("html",)).get_content()


def test_email_not_configured_is_reported(settings):
    from mktagent import mailer
    settings.email.to = []
    assert {"SMTP_HOST", "email.to in config.yaml (or EMAIL_TO)"} <= set(mailer.missing(settings))
    with pytest.raises(mailer.MailError, match="not configured"):
        mailer.send(settings, "s", "h", "t")


def test_email_to_from_env(monkeypatch):
    from mktagent.config import load_settings
    monkeypatch.setenv("EMAIL_TO", "a@x.test, b@x.test")
    assert load_settings().email.to == ["a@x.test", "b@x.test"]


def test_failure_email_when_the_run_crashes(conn, settings, smtp, monkeypatch, tmp_path):
    from mktagent import cli
    from mktagent import pipeline

    def boom(*a, **k):
        raise RuntimeError("Bedrock error 403")

    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(pipeline, "run_nightly", boom)
    with pytest.raises(RuntimeError):
        main(["run", "--offline"])
    assert "run failed" in smtp.sent[0]["Subject"] and "403" in smtp.sent[0].get_body(("plain",)).get_content()


# ---- CLI, daemon, research ----------------------------------------------------------------------

def test_cli_offline_run_end_to_end(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        "research: {google_news: false, bing_news: false, min_relevance: 0}\n"
        "platforms: {linkedin: {posts_per_run: 1}, reddit: {posts_per_run: 1, targets: [r/test], max_hashtags: 0}}\n")
    for k in ("MKT_CONFIG", "MKT_BRAND", "MKT_LLM"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("MKT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MKT_OUTPUT_DIR", str(tmp_path / "out"))
    main(["run", "--offline"])
    assert "5 articles and 2 posts written to" in capsys.readouterr().out
    assert list((tmp_path / "out").glob("teleon-research-*.xlsx"))
    main(["status"])
    status = json.loads(capsys.readouterr().out)
    assert status["posts_written"] == 2 and status["articles_summarised"] == 5 and status["email"] == "off"


def test_daemon_next_run():
    from mktagent.daemon import next_run
    tz = ZoneInfo("Europe/Paris")
    assert next_run(datetime(2026, 10, 20, 1, 0, tzinfo=tz), "02:00") == datetime(2026, 10, 20, 2, 0, tzinfo=tz)
    assert next_run(datetime(2026, 10, 20, 2, 0, tzinfo=tz), "02:00") == datetime(2026, 10, 21, 2, 0, tzinfo=tz)
    with pytest.raises(ValueError):
        next_run(datetime(2026, 10, 20, tzinfo=tz), "2am")


def test_daemon_survives_a_failed_run_and_stops(monkeypatch):
    import threading
    from mktagent import daemon
    stop, calls = threading.Event(), []

    def job():
        calls.append(1)
        stop.set()
        raise RuntimeError("one bad night")

    daemon.run_forever(job, lambda: "02:00", "UTC", stop=stop, run_now=True)
    assert calls == [1]


def test_bing_links_point_to_the_publisher():
    from mktagent.research.sources.web import BingNewsSource
    link = ("http://www.bing.com/news/apiclick.aspx?ref=FexRss&aid=&tid=x&url=https%3a%2f%2fwww.example.com"
            "%2fnews%2fai-act&c=1")
    assert BingNewsSource.direct_url(link) == "https://www.example.com/news/ai-act"
    assert BingNewsSource.direct_url("https://other.org/a") == "https://other.org/a"
    assert BingNewsSource.direct_url("http://www.bing.com/news/apiclick.aspx?url=javascript%3aalert(1)").startswith(
        "http://www.bing.com")


def test_cli_nightly_time(capsys):
    main(["nightly-time"])
    assert capsys.readouterr().out.strip().endswith("02:00")
    with pytest.raises(SystemExit):
        main(["nightly-time", "25:00"])


def test_run_lock_and_recovery(conn):
    ops.acquire_lock(conn, "nightly")
    with pytest.raises(ops.RunLocked):
        ops.acquire_lock(conn, "nightly")
    ops.release_lock(conn, "nightly")
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    conn.execute("INSERT INTO runs(kind, started_at) VALUES('nightly', ?)", (old,))
    assert ops.recover_interrupted_runs(conn) == 1


def test_backup_snapshot(conn, settings, tmp_path):
    _run(conn, settings)
    dest = backup(settings, config_dir=tmp_path / "nocfg")
    db = sqlite3.connect(dest / "agent.db")
    assert db.execute("SELECT COUNT(*) FROM generated_posts").fetchone()[0] == 3
    assert db.execute("SELECT COUNT(*) FROM article_summaries").fetchone()[0] == 5


def test_notification_opens_the_spreadsheet(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "notify", lambda title, body, target="": sent.append((title, target)))
    notify.after_nightly({"status": "ok", "articles": 5, "posts": 3, "file": "C:/x/r.xlsx"})
    notify.after_nightly({"status": "nothing_new"})
    assert sent == [("5 new articles summarised, 3 posts suggested", "C:/x/r.xlsx")]
