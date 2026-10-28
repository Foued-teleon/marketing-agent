"""Read and change the time of the Windows scheduled task that runs the agent every night.

The tasks are created by scripts/windows/install-tasks.ps1. Changing the trigger needs no admin rights
for the user who owns them, and keeps the task's other settings (wake from sleep, run when available).
Elsewhere (Linux, macOS, tests) these functions do nothing and return None.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

TASK_PATH = "\\Teleon Marketing\\"
NIGHTLY_TASK = "Nightly research"
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def validate_time(hhmm: str) -> None:
    if not _HHMM.match(hhmm or ""):
        raise ValueError(f"the time must look like 02:00 (got '{hhmm}')")


def _enabled() -> bool:
    return sys.platform == "win32" and os.getenv("MKT_WINTASKS", "on").lower() not in ("off", "false", "0")


def _ps(script: str, **env: str) -> subprocess.CompletedProcess:
    # Values go through environment variables, never into the script text.
    return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=30, env={**os.environ, **env},
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def nightly_task() -> dict | None:
    """{'exists': bool, 'time': 'HH:MM', 'next': 'YYYY-MM-DD HH:MM'} from Task Scheduler, or None off Windows."""
    if not _enabled():
        return None
    script = ("$t = Get-ScheduledTask -TaskPath $env:MKT_TP -TaskName $env:MKT_TN -ErrorAction SilentlyContinue;"
              "if (-not $t) { 'missing'; exit 0 };"
              "$i = Get-ScheduledTaskInfo -TaskPath $env:MKT_TP -TaskName $env:MKT_TN;"
              "([datetime]$t.Triggers[0].StartBoundary).ToString('HH:mm') + '|' + "
              "$(if ($i.NextRunTime) { $i.NextRunTime.ToString('yyyy-MM-dd HH:mm') } else { '' })")
    try:
        out = _ps(script, MKT_TP=TASK_PATH, MKT_TN=NIGHTLY_TASK).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if out == "missing" or "|" not in out:
        return {"exists": False, "time": "", "next": ""}
    t, nxt = out.split("|", 1)
    return {"exists": True, "time": t, "next": nxt}


def set_nightly_time(hhmm: str) -> tuple[bool, str] | None:
    """Move the nightly task to hhmm (local time). Returns (ok, message), or None off Windows."""
    validate_time(hhmm)
    if not _enabled():
        return None
    script = ("$ErrorActionPreference = 'Stop';"
              "if (-not (Get-ScheduledTask -TaskPath $env:MKT_TP -TaskName $env:MKT_TN -ErrorAction SilentlyContinue))"
              " { 'missing'; exit 0 };"
              "Set-ScheduledTask -TaskPath $env:MKT_TP -TaskName $env:MKT_TN"
              " -Trigger (New-ScheduledTaskTrigger -Daily -At $env:MKT_AT) | Out-Null; 'ok'")
    try:
        r = _ps(script, MKT_TP=TASK_PATH, MKT_TN=NIGHTLY_TASK, MKT_AT=hhmm)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"could not update the Windows task: {e}"
    out = r.stdout.strip()
    if out == "ok":
        return True, f"the nightly run now starts every day at {hhmm}"
    if out == "missing":
        return False, "the Windows scheduled task is not installed - run the setup to create it"
    return False, "could not update the Windows task: " + (r.stderr.strip().splitlines() or ["unknown error"])[-1][:200]
