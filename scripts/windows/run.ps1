# Launcher used by the scheduled task. Runs the agent from the project folder and logs to data\logs.
param(
    [ValidateSet("nightly")][string]$Job = "nightly"
)
$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $Root
$env:MKT_LOG_FILE = Join-Path $Root "data\logs\$Job.log"
# python.exe -m mktagent (not mktagent.exe): Smart App Control can block the unsigned launcher pip generates.
$py = Join-Path $Root ".venv\Scripts\python.exe"
& $py -m mktagent run
exit $LASTEXITCODE
