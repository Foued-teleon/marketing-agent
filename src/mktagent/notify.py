"""Desktop notifications (Windows toast). Clicking "posts ready" opens the new spreadsheet.
Best effort: a failed notification never breaks a run. Disable with MKT_NOTIFY=off."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("mktagent.notify")

# Toast XML is built in PowerShell from environment variables, so no text is ever interpolated into code.
_PS = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$esc = { param($s) [System.Security.SecurityElement]::Escape($s) }
$open = if ($env:MKT_TOAST_URL) { " activationType='protocol' launch='$(& $esc $env:MKT_TOAST_URL)'" } else { "" }
$xml = "<toast$open><visual><binding template='ToastGeneric'>" +
       "<text>$(& $esc $env:MKT_TOAST_TITLE)</text><text>$(& $esc $env:MKT_TOAST_BODY)</text></binding></visual></toast>"
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument
$doc.LoadXml($xml)
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show(
    [Windows.UI.Notifications.ToastNotification]::new($doc))
"""


def enabled() -> bool:
    return sys.platform == "win32" and os.getenv("MKT_NOTIFY", "on").strip().lower() not in {"0", "off", "false", "no"}


def notify(title: str, body: str, target: str = "") -> bool:
    """target: a file or folder opened when the notification is clicked."""
    if not enabled():
        return False
    env = {**os.environ, "MKT_TOAST_TITLE": title[:120], "MKT_TOAST_BODY": body[:300],
           "MKT_TOAST_URL": Path(target).resolve().as_uri() if target else ""}
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS], env=env,
                       capture_output=True, timeout=20, check=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("desktop notification failed: %s", e)
        return False


def after_nightly(result: dict) -> None:
    status = result.get("status")
    if status == "budget_exceeded":
        notify("Marketing agent stopped", "The AI budget limit was reached (budget in config/config.yaml).")
    elif status == "ok":
        a, n = result.get("articles", 0), result.get("posts", 0)
        notify(f"{a} new article{'s' if a != 1 else ''} summarised, {n} post{'s' if n != 1 else ''} suggested",
               "Open the spreadsheet." + (" It was also emailed." if result.get("email") == "sent" else ""),
               result["file"])


def after_error(err: str) -> None:
    notify("Marketing agent run failed", err[:200])
