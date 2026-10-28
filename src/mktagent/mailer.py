"""The daily email: a short HTML digest of the articles + posts, with the Excel file attached. Plain SMTP,
so it works with Microsoft 365, Google Workspace, Amazon SES (SMTP) or any company mail server.

Connection settings and the password come from .env only (SMTP_*); recipients from config.yaml or EMAIL_TO.
All text from the research is HTML-escaped: articles are untrusted input."""
from __future__ import annotations

import html
import logging
import mimetypes
import os
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Settings, redact

log = logging.getLogger("mktagent.mail")

PLATFORM_NAMES = {"linkedin": "LinkedIn", "reddit": "Reddit"}


class MailError(RuntimeError):
    pass


def smtp_config() -> dict:
    security = os.getenv("SMTP_SECURITY", "starttls").strip().lower()
    port = int(os.getenv("SMTP_PORT") or (465 if security == "ssl" else 587))
    user = os.getenv("SMTP_USER", "")
    return {"host": os.getenv("SMTP_HOST", ""), "port": port, "user": user,
            "password": os.getenv("SMTP_PASSWORD", ""), "sender": os.getenv("SMTP_FROM") or user,
            "security": security}


def missing(s: Settings) -> list[str]:
    """What still has to be configured before an email can be sent (empty list = ready)."""
    c = smtp_config()
    out = [k for k, v in (("SMTP_HOST", c["host"]), ("SMTP_FROM or SMTP_USER", c["sender"])) if not v]
    if not s.email.to:
        out.append("email.to in config.yaml (or EMAIL_TO)")
    if c["security"] not in ("starttls", "ssl", "none"):
        out.append("SMTP_SECURITY must be starttls, ssl or none")
    return out


def _connect(c: dict, timeout: int = 30) -> smtplib.SMTP:
    ctx = ssl.create_default_context()
    if c["security"] == "ssl":
        srv: smtplib.SMTP = smtplib.SMTP_SSL(c["host"], c["port"], timeout=timeout, context=ctx)
    else:
        srv = smtplib.SMTP(c["host"], c["port"], timeout=timeout)
        if c["security"] == "starttls":
            srv.starttls(context=ctx)
    if c["user"]:
        srv.login(c["user"], c["password"])
    return srv


def check_login() -> None:
    """Connect and log in without sending anything (used by `doctor`)."""
    c = smtp_config()
    try:
        with _connect(c, timeout=15):
            pass
    except (OSError, smtplib.SMTPException) as e:
        raise MailError(redact(f"{type(e).__name__}: {e}")[:300]) from e


def send(s: Settings, subject: str, html_body: str, text_body: str, attachments: list[Path] = ()) -> None:
    if problems := missing(s):
        raise MailError("email is not configured: " + ", ".join(problems))
    c = smtp_config()
    msg = EmailMessage()
    msg["From"] = c["sender"]
    msg["To"] = ", ".join(s.email.to)
    msg["Subject"] = " ".join(subject.split())  # no line breaks: header injection is impossible
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=c["sender"].rsplit("@", 1)[-1] or None)
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    for p in attachments:
        mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        maintype, subtype = mime.split("/", 1)
        msg.add_attachment(p.read_bytes(), maintype=maintype, subtype=subtype, filename=p.name)
    try:
        with _connect(c) as srv:
            srv.send_message(msg)
    except (OSError, smtplib.SMTPException) as e:
        raise MailError(redact(f"could not send the email: {type(e).__name__}: {e}")[:300]) from e
    log.info("email sent to %d recipient(s), %d attachment(s)", len(s.email.to), len(attachments))


# ---- content ------------------------------------------------------------------------------------

def _today(s: Settings) -> str:
    return datetime.now(ZoneInfo(s.timezone)).strftime("%Y-%m-%d")


def digest(s: Settings, articles: list[dict], posts: list[dict], file_name: str) -> tuple[str, str, str]:
    """(subject, html, text) for the daily email."""
    from .export import source_label

    e = html.escape
    subject = s.email.subject.replace("{date}", _today(s))
    li = [f'<li style="margin:0 0 12px"><a href="{e(a["url_canonical"], quote=True)}">{e(a["title"])}</a>'
          f'<span style="color:#6b665a"> - {e(a.get("competitor") or source_label(a))}</span><br>'
          f'{e(a["summary"])}'
          + (f'<br><i style="color:#6b665a">Why it matters: {e(a["why_it_matters"])}</i>' if a.get("why_it_matters") else "")
          + "</li>" for a in articles]
    pi = [f"<li>{e(PLATFORM_NAMES.get(p['platform'], p['platform']))} ({e(p['target'])}): "
          f"{e(p['title'] or p['body'][:90])}</li>" for p in posts]
    body = (f'<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#0c0c0a;max-width:720px">'
            f"<h2 style=\"font-weight:500\">{e(subject)}</h2>"
            f"<p><b>{len(articles)}</b> new article{'s' if len(articles) != 1 else ''} summarised"
            + (f" and <b>{len(posts)}</b> suggested post{'s' if len(posts) != 1 else ''} (with Claude image prompts)"
               if posts else "")
            + f". Everything is in the attached <b>{e(file_name)}</b>.</p>"
            + (f"<h3>Articles</h3><ol>{''.join(li)}</ol>" if li else "")
            + (f"<h3>Suggested posts</h3><ul>{''.join(pi)}</ul><p>The text, hashtags and image prompt of each post "
               "are in the <b>Posts</b> sheet. Check the <b>Checks</b> column before posting.</p>" if pi else "")
            + '<p style="color:#6b665a;font-size:12px">Sent automatically by the Teleon marketing agent. '
              "Summaries are written by AI from the articles: open the link before quoting a fact.</p></div>")
    text = "\n".join([subject, "", f"{len(articles)} new articles, {len(posts)} suggested posts. See {file_name}.", ""]
                     + [f"- {a['title']}\n  {a['url_canonical']}\n  {a['summary']}\n" for a in articles]
                     + (["Posts:"] + [f"- {PLATFORM_NAMES.get(p['platform'], p['platform'])}: {p['title'] or p['body'][:90]}"
                                       for p in posts] if posts else []))
    return subject, body, text


def nothing_new(s: Settings) -> tuple[str, str, str]:
    subject = s.email.subject.replace("{date}", _today(s)) + " (nothing new)"
    msg = "No new relevant articles were found since the last run."
    return subject, f"<p>{msg}</p>", msg


def failure(s: Settings, error: str) -> tuple[str, str, str]:
    subject = f"Teleon marketing agent: run failed ({_today(s)})"
    msg = f"Tonight's run failed: {redact(error)[:500]}\n\nRun `python -m mktagent doctor` on the server for details."
    return subject, f"<pre style=\"white-space:pre-wrap\">{html.escape(msg)}</pre>", msg
