# One-time setup of the Teleon marketing agent on a Windows PC.
#
#   Right-click the project folder > Open in Terminal, then run:
#   powershell -ExecutionPolicy Bypass -File scripts\windows\setup.ps1
#
# Safe to run again: existing settings and data are kept.
param(
    [string]$NightlyTime = "",        # e.g. 06:00; default: keep the current time (02:00 at first)
    [switch]$NoTasks                  # skip creating the scheduled task
)
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $Root
$TaskFolder = "\Teleon Marketing\"
$Utf8 = New-Object System.Text.UTF8Encoding($false)

function Step($msg) { Write-Host ""; Write-Host "==> $msg" -ForegroundColor Cyan }
function Ok($msg) { Write-Host "    OK  $msg" -ForegroundColor Green }

function Get-EnvValue([string]$Key) {
    if (-not (Test-Path ".env")) { return "" }
    foreach ($line in [IO.File]::ReadAllLines("$Root\.env")) {
        if ($line -match "^\s*$Key=(.*)$") { return $Matches[1].Trim() }
    }
    return ""
}

function Set-EnvValue([string]$Key, [string]$Value) {
    $lines = [System.Collections.Generic.List[string]]([IO.File]::ReadAllLines("$Root\.env"))
    $done = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match "^\s*$Key=") { $lines[$i] = "$Key=$Value"; $done = $true }
    }
    if (-not $done) { $lines.Add("$Key=$Value") }
    [IO.File]::WriteAllLines("$Root\.env", $lines, $Utf8)
}

function Read-Secret([string]$Prompt) {
    $sec = Read-Host -Prompt $Prompt -AsSecureString
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

# ---------------------------------------------------------------------------------------------
Step "Checking Python (3.11 or newer)"
$Python = $null
foreach ($cand in @("py -3.13", "py -3.12", "py -3.11", "py -3", "python")) {
    $parts = $cand.Split(" ")
    try {
        $out = & $parts[0] @($parts[1..9] | Where-Object { $_ }) -c "import sys; print(sys.version_info >= (3, 11))" 2>$null
        if ($out -eq "True") { $Python = $parts; break }
    } catch { }
}
if (-not $Python) {
    Write-Host "Python 3.11+ was not found. Install it with:" -ForegroundColor Yellow
    Write-Host "    winget install Python.Python.3.12" -ForegroundColor Yellow
    Write-Host "then close this window, open a new terminal and run this setup again."
    exit 1
}
Ok ("Using " + ($Python -join " "))

Step "Installing the agent into .venv (a private Python environment)"
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & $Python[0] @($Python[1..9] | Where-Object { $_ }) -m venv .venv
}
$Py = "$Root\.venv\Scripts\python.exe"
& $Py -m pip install --quiet --upgrade pip
& $Py -m pip install --quiet -e .
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
Ok "installed"

Step "Preparing configuration"
foreach ($n in @("config", "brand")) {
    if (-not (Test-Path "config\$n.yaml")) { Copy-Item "config\$n.example.yaml" "config\$n.yaml"; Ok "created config\$n.yaml" }
}
if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env"; Ok "created .env" }

$hasKey = (Get-EnvValue "AWS_BEARER_TOKEN_BEDROCK") -or [Environment]::GetEnvironmentVariable("AWS_BEARER_TOKEN_BEDROCK", "User") -or (Get-EnvValue "AWS_PROFILE")
if (-not $hasKey) {
    $key = Read-Secret "Paste the Amazon Bedrock API key (Enter to skip for now)"
    if ($key) { Set-EnvValue "AWS_BEARER_TOKEN_BEDROCK" $key; Ok "Bedrock key saved in .env" }
    $key = $null
} else { Ok "Bedrock credentials found" }

Step "Creating the database and the output folder"
& $Py -m mktagent init | Out-Null
New-Item -ItemType Directory -Force "data\logs", "output" | Out-Null
Ok "data\agent.db ready, spreadsheets go to $Root\output"

# Keep the current time of the task when setup runs again, unless -NightlyTime is given.
if (-not $NightlyTime) { $NightlyTime = (& $Py -m mktagent nightly-time | Select-Object -Last 1) }
if ($NightlyTime -notmatch '^\d\d:\d\d$') { $NightlyTime = "02:00" }

# ---------------------------------------------------------------------------------------------
if (-not $NoTasks) {
    Step "Scheduling the agent (Windows Task Scheduler, folder '$TaskFolder')"
    & "$Root\scripts\windows\install-tasks.ps1" -NightlyTime $NightlyTime -TaskFolder $TaskFolder
}

Step "Adding a desktop shortcut to the posts folder"
$desktop = [Environment]::GetFolderPath("Desktop")
$old = "$desktop\Teleon Marketing.url"
if (Test-Path $old) { Remove-Item $old }   # the old dashboard link
$lnk = (New-Object -ComObject WScript.Shell).CreateShortcut("$desktop\Teleon Marketing posts.lnk")
$lnk.TargetPath = "$Root\output"
$lnk.Save()
Ok "'Teleon Marketing posts' on the desktop opens the folder with the spreadsheets"

Step "Checking everything"
& $Py -m mktagent doctor

Write-Host ""
Write-Host "Setup complete. Every day at $NightlyTime the agent writes a new spreadsheet in the output folder." -ForegroundColor Green
Write-Host "Make one now:  .venv\Scripts\python.exe -m mktagent run"
