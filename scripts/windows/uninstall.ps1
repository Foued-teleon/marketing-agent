# Removes the scheduled task and the desktop shortcut. Data, spreadsheets, configuration and .env are kept.
#   powershell -ExecutionPolicy Bypass -File scripts\windows\uninstall.ps1
$TaskFolder = "\Teleon Marketing\"
Get-ScheduledTask -TaskPath $TaskFolder -ErrorAction SilentlyContinue | ForEach-Object {
    Stop-ScheduledTask -TaskPath $TaskFolder -TaskName $_.TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskPath $TaskFolder -TaskName $_.TaskName -Confirm:$false
    Write-Host "removed task $($_.TaskName)"
}
foreach ($name in @("Teleon Marketing posts.lnk", "Teleon Marketing.url")) {
    $shortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) $name
    if (Test-Path $shortcut) { Remove-Item $shortcut; Write-Host "removed desktop shortcut $name" }
}
Write-Host "Done. Your data\ and output\ folders were not touched."
