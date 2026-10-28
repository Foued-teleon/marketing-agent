# Installing the marketing agent on Windows

About 5 minutes. You need the Bedrock API key.

## 1. Get the project

Clone the repository, for example to `C:\TeleonMarketing\marketing-agent`. If you copy the folder from another PC instead, **leave these out:**

| Leave out | Why |
|---|---|
| `.venv\` | The setup recreates it |
| `.env` | It holds secrets. The setup asks for the key instead |
| `data\`, `output\` | Optional. Copy them only to keep the research and spreadsheets you already have |

A path outside OneDrive is best, because OneDrive can lock the database while it syncs.

## 2. Install Python (only if it is not installed)

```powershell
winget install Python.Python.3.12
```

Close the terminal afterwards and open a new one.

## 3. Run the setup

```powershell
cd C:\TeleonMarketing\marketing-agent
powershell -ExecutionPolicy Bypass -File scripts\windows\setup.ps1
```

It asks for the **Bedrock API key**: paste it (nothing appears on screen while you paste). Then it:

- installs everything
- creates the database and the `output` folder
- schedules the background run (every day at 02:00)
- adds a **"Teleon Marketing posts"** shortcut to the desktop that opens the `output` folder
- runs a health check

The **WARN** lines in the health check are normal. Only **FAIL** needs fixing.

To run at another time:

```powershell
cd C:\TeleonMarketing\marketing-agent
.\.venv\Scripts\python.exe -m mktagent nightly-time 06:00
```

## 4. Email

Open `.env` with Notepad and fill in `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USER`, `SMTP_PASSWORD` and `EMAIL_TO`. Each line in `.env.example` has examples for Microsoft 365, Google and Amazon SES. Then set `email: enabled: true` in `config\config.yaml` and test:

```powershell
cd C:\TeleonMarketing\marketing-agent
.\.venv\Scripts\python.exe -m mktagent email-test
```

## 5. First run (results today instead of tomorrow)

```powershell
cd C:\TeleonMarketing\marketing-agent
.\.venv\Scripts\python.exe -m mktagent run
```

It takes about 5 minutes and costs under one cent. At the end it prints the path of the new spreadsheet, `output\teleon-research-<date>.xlsx`, and emails it to the recipients.

## What runs in the background

There is one task in Windows **Task Scheduler**, in the folder *Teleon Marketing*:

| Task | When | What |
|---|---|---|
| Nightly research | Every day at 02:00 | Research, then article summaries, then suggested posts, then `output\teleon-research-<date>.xlsx` (+ CSV), then the email. It runs hidden, with no window. **It wakes the PC from sleep**, and if the PC was off it runs at the next start-up. Afterwards it backs up the data |

For waking from sleep to work, allow wake timers in Windows: *Control Panel → Power Options → Change plan settings → Change advanced power settings → Sleep → Allow wake timers → Enable*.

## Checking, logs, backups

| What | How |
|---|---|
| Health check | `.\.venv\Scripts\python.exe -m mktagent doctor` |
| Last run and latest file | `.\.venv\Scripts\python.exe -m mktagent status` |
| Resend the latest email | `.\.venv\Scripts\python.exe -m mktagent send-email` |
| Log | `data\logs\nightly.log` |
| Backups | `data\backups\<date>\` after every run. The newest 14 are kept |
| Remove the task | `powershell -ExecutionPolicy Bypass -File scripts\windows\uninstall.ps1`. Data and spreadsheets are kept |
