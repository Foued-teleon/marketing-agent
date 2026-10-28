"""Command line entry point: `python -m mktagent <command>`. There is no UI: the agent runs in the background
(`daemon`, a systemd timer, cron or the Windows scheduled task) and delivers by email.

One run: 1 research -> 2 article summaries (cheap model) -> 3 suggested posts with Claude image prompts
-> 4 output/teleon-research-<date>.xlsx (+ CSV), emailed to the recipients. Nothing is ever posted."""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from pathlib import Path

from .config import load_settings


def _conn(s):
    from .db import connect
    return connect(s.db_path)


def cmd_init(_args) -> None:
    for name in ("config", "brand"):
        src, dst = Path(f"config/{name}.example.yaml"), Path(f"config/{name}.yaml")
        if not dst.exists():
            shutil.copy(src, dst)
            print(f"created {dst}")
    if not Path(".env").exists():
        shutil.copy(".env.example", ".env")
        print("created .env - add the Bedrock API key (AWS_BEARER_TOKEN_BEDROCK)")
    s = load_settings()
    _conn(s)
    s.output_dir.mkdir(parents=True, exist_ok=True)
    print(f"database ready at {s.db_path}, spreadsheets go to {s.output_dir.resolve()}")


def _email_failure(s, error: str) -> None:
    from . import mailer
    if s.email.enabled and s.email.notify_errors and not mailer.missing(s):
        try:
            mailer.send(s, *mailer.failure(s, error))
        except mailer.MailError as e:
            logging.getLogger("mktagent.mail").error("could not email the failure either: %s", e)


def cmd_run(args) -> None:
    from . import notify
    from .backup import backup
    from .pipeline import run_nightly
    s = load_settings()
    if args.offline:
        s.llm.provider = "stub" if not args.real_llm else s.llm.provider
    if args.no_email:
        s.email.enabled = False
    conn = _conn(s)
    try:
        result = run_nightly(conn, s, offline=args.offline)
    except Exception as e:
        notify.after_error(f"{type(e).__name__}: {e}")
        _email_failure(s, f"{type(e).__name__}: {e}")
        raise
    print(json.dumps(result, indent=2, default=str))
    if result.get("status") == "ok":
        print(f"\n{result['articles']} articles and {result['posts']} posts written to {result['file']}")
    elif result.get("status") == "budget_exceeded":
        _email_failure(s, result.get("error", "AI budget reached"))
    notify.after_nightly(result)
    if not args.offline:
        try:
            backup(s)
        except Exception as e:  # a failed backup must not hide a successful run
            logging.getLogger("mktagent.backup").error("backup failed: %s", e)
    if str(result.get("email", "")).startswith("failed"):
        sys.exit(f"the spreadsheet was written but the email failed: {result['email'][8:]}")


def cmd_send_email(_args) -> None:
    """Send the newest spreadsheet again (e.g. after fixing the SMTP settings)."""
    from .pipeline import deliver, latest_export
    s = load_settings()
    s.email.enabled = True
    conn = _conn(s)
    latest = latest_export(conn, s)
    if latest is None:
        sys.exit("no spreadsheet in the output folder yet - run `mktagent run` first")
    articles, posts, xlsx = latest
    res = deliver(conn, s, None, articles, posts, xlsx)["email"]
    if res != "sent":
        sys.exit(res)
    print(f"sent {xlsx.name} to {', '.join(s.email.to)}")


def cmd_email_test(_args) -> None:
    from . import mailer
    s = load_settings()
    if problems := mailer.missing(s):
        sys.exit("email is not configured: " + ", ".join(problems))
    try:
        mailer.send(s, "Teleon marketing agent: test email",
                    "<p>This is a test. The daily research email will look like this, with the Excel attached.</p>",
                    "This is a test. The daily research email will arrive like this, with the Excel attached.")
    except mailer.MailError as e:
        sys.exit(str(e))
    print(f"test email sent to {', '.join(s.email.to)}")


def cmd_daemon(args) -> None:
    from .daemon import run_forever
    s = load_settings()

    def job():
        cmd_run(argparse.Namespace(offline=False, real_llm=False, no_email=False))

    def daily_time() -> str:
        return load_settings().schedule.daily_time  # re-read so a changed time applies without a restart

    logging.getLogger("mktagent").info("daemon started: every day at %s (%s)", s.schedule.daily_time, s.timezone)
    run_forever(job, daily_time, s.timezone, run_now=args.run_now)


def cmd_research(args) -> None:
    from .pipeline import run_research
    s = load_settings()
    print(json.dumps(run_research(_conn(s), s, offline=args.offline), indent=2))


def cmd_doctor(args) -> None:
    from .doctor import run
    sys.exit(run(check_ai=not args.no_ai))


def cmd_backup(_args) -> None:
    from .backup import backup
    print(f"backup written to {backup(load_settings())}")


def cmd_recover(args) -> None:
    from .ops import recover_interrupted_runs, release_lock
    s = load_settings()
    conn = _conn(s)
    out = {"interrupted_runs": recover_interrupted_runs(conn)}
    if args.unlock:
        release_lock(conn, "nightly")
        out["unlocked"] = True
    print(json.dumps(out))


def cmd_nightly_time(args) -> None:
    from . import wintasks
    if args.time:
        try:
            res = wintasks.set_nightly_time(args.time)
        except ValueError as e:
            sys.exit(str(e))
        if res:
            print(("" if res[0] else "warning: ") + res[1])
            if not res[0]:
                sys.exit(1)
    task = wintasks.nightly_task()
    print(task["time"] if task and task["exists"] else (args.time or "02:00"))


def cmd_status(_args) -> None:
    from .llm.client import spent
    s = load_settings()
    conn = _conn(s)
    last = conn.execute("SELECT started_at, status FROM runs WHERE kind='nightly' ORDER BY id DESC LIMIT 1").fetchone()
    files = sorted(s.output_dir.glob("teleon-research-*.xlsx"))
    print(json.dumps({"llm_provider": s.llm.provider, "model": s.llm.default_model,
                      "spent_today_usd": round(spent(conn, "day"), 4),
                      "spent_month_usd": round(spent(conn, "month"), 4),
                      "last_run": dict(last) if last else None,
                      "articles_summarised": conn.execute("SELECT COUNT(*) n FROM article_summaries").fetchone()["n"],
                      "posts_written": conn.execute("SELECT COUNT(*) n FROM generated_posts").fetchone()["n"],
                      "email": "on, to " + ", ".join(s.email.to) if s.email.enabled else "off",
                      "latest_file": str(files[-1].resolve()) if files else None}, indent=2))


def main(argv: list[str] | None = None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file := os.getenv("MKT_LOG_FILE"):
        from logging.handlers import RotatingFileHandler
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(log_file, maxBytes=2_000_000, backupCount=3, encoding="utf-8"))
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), handlers=handlers,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    from .net import use_system_certificates
    use_system_certificates()
    p = argparse.ArgumentParser(prog="mktagent")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create config files, the database and the output folder").set_defaults(fn=cmd_init)
    n = sub.add_parser("run", aliases=["run-nightly"],
                       help="research, summaries, posts -> output/teleon-research-<date>.xlsx, then email it")
    n.add_argument("--offline", action="store_true", help="sample research data + stub LLM (no keys needed)")
    n.add_argument("--real-llm", action="store_true", help="with --offline: still call Bedrock")
    n.add_argument("--no-email", action="store_true", help="write the spreadsheet but do not email it")
    n.set_defaults(fn=cmd_run)
    sub.add_parser("send-email", help="email the newest spreadsheet again").set_defaults(fn=cmd_send_email)
    sub.add_parser("email-test", help="send a test email to check the SMTP settings").set_defaults(fn=cmd_email_test)
    dm = sub.add_parser("daemon", help="stay running and do a run every day at schedule.daily_time (Docker / VM)")
    dm.add_argument("--run-now", action="store_true", help="also do one run immediately at start")
    dm.set_defaults(fn=cmd_daemon)
    rs = sub.add_parser("research", help="collect research only (no AI, no cost) to test sources and keywords")
    rs.add_argument("--offline", action="store_true")
    rs.set_defaults(fn=cmd_research)
    nt = sub.add_parser("nightly-time", help="Windows only: show or set the time of the scheduled task (HH:MM)")
    nt.add_argument("time", nargs="?")
    nt.set_defaults(fn=cmd_nightly_time)
    dr = sub.add_parser("doctor", help="check the installation (config, AI key, internet, output folder, task)")
    dr.add_argument("--no-ai", action="store_true", help="skip the tiny Bedrock test call")
    dr.set_defaults(fn=cmd_doctor)
    rc = sub.add_parser("recover", help="close runs interrupted by a crash or power cut")
    rc.add_argument("--unlock", action="store_true", help="also clear a stuck run lock")
    rc.set_defaults(fn=cmd_recover)
    sub.add_parser("backup", help="snapshot the database and config into data/backups").set_defaults(fn=cmd_backup)
    sub.add_parser("status", help="last run, AI spend and the latest spreadsheet").set_defaults(fn=cmd_status)
    args = p.parse_args(argv)
    log = logging.getLogger("mktagent")
    log.info("command '%s' started", args.cmd)
    try:
        args.fn(args)
    finally:
        log.info("command '%s' finished", args.cmd)


if __name__ == "__main__":
    main()
