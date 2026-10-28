# Creates (or updates) the Windows scheduled task that runs the agent in the background. Called by setup.ps1.
#   powershell -ExecutionPolicy Bypass -File scripts\windows\install-tasks.ps1 [-NightlyTime 02:00]
param(
    [string]$NightlyTime = "02:00",
    [string]$TaskFolder = "\Teleon Marketing\"
)
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$runner = "$Root\scripts\windows\run.ps1"
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

# Older versions also had a publishing task and a dashboard: remove them.
foreach ($old in @("Publish approved posts", "Dashboard")) {
    if (Get-ScheduledTask -TaskPath $TaskFolder -TaskName $old -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskPath $TaskFolder -TaskName $old -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskPath $TaskFolder -TaskName $old -Confirm:$false
        Write-Host "    OK  removed the old task '$old'" -ForegroundColor Green
    }
}

# Research + posts + spreadsheet, hidden. Wakes the PC from sleep; runs at the next start-up if the PC was off.
$action = New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $Root `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runner`""
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskPath $TaskFolder -TaskName "Nightly research" -Force -Principal $principal `
    -Action $action -Settings $settings -Trigger (New-ScheduledTaskTrigger -Daily -At $NightlyTime) `
    -Description "Research, article summaries and suggested posts, saved to output\teleon-research-<date>.xlsx and emailed." | Out-Null
Write-Host "    OK  The agent runs in the background every day at $NightlyTime" -ForegroundColor Green
