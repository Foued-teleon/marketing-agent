"""`mktagent doctor`: checks the whole installation and says what to fix, in plain words."""
from __future__ import annotations

import os
import sys

import httpx

from .config import load_settings

OK, WARN, FAIL = "OK  ", "WARN", "FAIL"


def run(check_ai: bool = True) -> int:
    results: list[tuple[str, str, str]] = []
    tty = sys.stdout.isatty()
    if tty and sys.platform == "win32":
        os.system("")  # enables ANSI colours in classic Windows consoles

    def add(status, name, detail=""):
        results.append((status, name, detail))
        color = {"OK  ": "\033[32m", "WARN": "\033[33m", "FAIL": "\033[31m"}[status] if tty else ""
        reset = "\033[0m" if tty else ""
        print(f"  {color}{status}{reset}  {name}{(' - ' + detail) if detail else ''}", flush=True)

    print("Teleon marketing agent - health check\n")
    add(OK if sys.version_info >= (3, 11) else FAIL, "Python", sys.version.split()[0])

    try:
        s = load_settings()
    except Exception as e:  # noqa: BLE001
        add(FAIL, "Configuration", f"config/config.yaml or brand.yaml is invalid: {e}")
        return 1
    on = [n for n, p in s.platforms.items() if p.enabled]
    add(OK, "Configuration", f"{len(s.research.competitors)} competitors, {len(s.research.keywords)} topics, "
                             f"platforms on: {', '.join(on) or 'none'}")

    try:
        from .db import connect
        conn = connect(s.db_path)
        last = conn.execute("SELECT * FROM runs WHERE kind='nightly' ORDER BY id DESC LIMIT 1").fetchone()
        detail = f"last nightly run: {last['started_at'][:16]} ({last['status']})" if last else "no nightly run yet"
        add(OK if not last or last["status"] == "ok" else WARN, "Database", detail)
    except Exception as e:  # noqa: BLE001
        add(FAIL, "Database", str(e))

    try:
        httpx.get("https://news.google.com/rss", timeout=15, follow_redirects=True).raise_for_status()
        add(OK, "Internet (HTTPS)")
    except Exception as e:  # noqa: BLE001
        add(FAIL, "Internet (HTTPS)", str(e)[:150])

    has_creds = bool(os.getenv("AWS_BEARER_TOKEN_BEDROCK") or os.getenv("AWS_PROFILE")
                     or os.getenv("AWS_ACCESS_KEY_ID"))
    if s.llm.provider == "stub":
        add(WARN, "AI (Bedrock)", "MKT_LLM=stub - offline test mode, no real AI")
    elif not has_creds:
        add(FAIL, "AI (Bedrock)", "no Bedrock API key - set AWS_BEARER_TOKEN_BEDROCK in .env")
    elif check_ai:
        try:
            from .llm.client import BedrockBackend
            b = BedrockBackend(s.llm.region, s.llm.bedrock_api)
            b.client.messages.create(model=s.llm.default_model, max_tokens=5,
                                     messages=[{"role": "user", "content": "Reply OK"}])
            add(OK, "AI (Bedrock)", f"{s.llm.default_model} in {s.llm.region}")
        except Exception as e:  # noqa: BLE001
            add(FAIL, "AI (Bedrock)", f"{s.llm.default_model}: {str(e)[:180]}")
    else:
        add(OK, "AI (Bedrock)", "credentials present (not tested)")

    try:
        import openpyxl  # noqa: F401 - writes the Excel file
        s.output_dir.mkdir(parents=True, exist_ok=True)
        probe = s.output_dir / ".write-test"
        probe.write_text("ok")
        probe.unlink()
        add(OK, "Output folder", str(s.output_dir.resolve()))
    except ImportError:
        add(FAIL, "Output folder", "openpyxl missing - run the setup again (pip install -e .)")
    except OSError as e:
        add(FAIL, "Output folder", f"cannot write to {s.output_dir}: {e}")

    from . import mailer
    if not s.email.enabled:
        add(WARN, "Email", "off - set email.enabled: true in config/config.yaml to receive the spreadsheet")
    elif problems := mailer.missing(s):
        add(FAIL, "Email", "missing " + ", ".join(problems))
    else:
        try:
            mailer.check_login()
            add(OK, "Email", f"SMTP login OK, sends to {', '.join(s.email.to)} (test: `mktagent email-test`)")
        except mailer.MailError as e:
            add(FAIL, "Email", str(e))

    if sys.platform == "win32" and os.getenv("MKT_WINTASKS", "on").lower() not in ("off", "false", "0"):
        from .wintasks import nightly_task
        t = nightly_task()
        if t and t["exists"]:
            add(OK, "Nightly task", f"every day at {t['time']} (next run {t['next'] or 'unknown'})")
        else:
            add(WARN, "Nightly task", r"missing - run scripts\windows\setup.ps1 (not needed with the daemon)")

    fails = sum(r[0] == FAIL for r in results)
    print(f"\n{'All good.' if not fails else f'{fails} problem(s) to fix.'}")
    return 1 if fails else 0
