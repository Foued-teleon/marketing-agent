# Deploying on a VM

The agent has no UI and doesn't listen on any port. It only makes outgoing HTTPS calls (news sites, Bedrock) and one SMTP connection, so the VM needs **no inbound ports** besides SSH. A small VM is enough: 1 vCPU, 1 GB RAM, 5 GB disk.

You need:
- the Bedrock API key
- an SMTP mailbox for sending
- the list of recipients

## 1. Copy the project and fill in `.env`

```bash
scp teleon-marketing-agent.zip user@vm:~
ssh user@vm
unzip teleon-marketing-agent.zip && cd marketing-agent
cp .env.example .env && chmod 600 .env && nano .env
```

Fill in these values in `.env`:

| Key | Example |
|---|---|
| `AWS_BEARER_TOKEN_BEDROCK` | the Bedrock API key |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_SECURITY` | Microsoft 365: `smtp.office365.com` / `587` / `starttls`. Google: `smtp.gmail.com` / `587` / `starttls` (with an app password). Amazon SES: `email-smtp.us-east-1.amazonaws.com` / `587` / `starttls` |
| `SMTP_USER` / `SMTP_PASSWORD` | the sending mailbox and its password or app password |
| `SMTP_FROM` | the sender address (defaults to `SMTP_USER`) |
| `EMAIL_TO` | `meriem@teleon.ai,lead@teleon.ai` |

Then, in `config/config.yaml`, set `email: enabled: true`, and set `timezone` and `schedule.daily_time` if needed.

## 2a. With Docker (recommended)

Install Docker if it isn't there yet (`curl -fsSL https://get.docker.com | sh`), then:

```bash
cd ~/marketing-agent
mkdir -p data output
export UID GID=$(id -g)        # the container writes data/ and output/ as you (default 1000:1000)
docker compose run --rm agent python -m mktagent doctor       # everything OK?
docker compose run --rm agent python -m mktagent email-test   # test email received?
docker compose run --rm agent python -m mktagent run          # first real run + email
docker compose up -d --build                                  # then every day at schedule.daily_time
```

| Task | Command |
|---|---|
| Logs | `docker compose logs -f` |
| Change the time | edit `schedule.daily_time` in `config/config.yaml`; it applies within 5 minutes, no restart needed |
| Update to a new version | unzip it over the folder, then `docker compose up -d --build`. `data/`, `output/`, `.env` and `config/` are kept |
| Stop | `docker compose down` |

## 2b. Without Docker (systemd timer)

You need Python 3.11+ (`sudo apt install python3 python3-venv`). Then:

```bash
cd ~/marketing-agent
sudo bash scripts/linux/install.sh 02:00
sudo cp .env /opt/teleon-marketing-agent/.env && sudo chown mktagent: /opt/teleon-marketing-agent/.env
cd /opt/teleon-marketing-agent
sudo -u mktagent .venv/bin/python -m mktagent doctor
sudo -u mktagent .venv/bin/python -m mktagent email-test
sudo systemctl start teleon-marketing.service       # first real run now
```

The installer puts the agent in `/opt/teleon-marketing-agent` and runs it as the unprivileged user `mktagent`. The systemd timer starts it every day at the given time, in the VM's time zone. If the VM was off at that time, it runs as soon as the VM is back.

| Task | Command |
|---|---|
| Next run | `systemctl list-timers teleon-marketing.timer` |
| Logs | `journalctl -u teleon-marketing.service -n 200` |
| Change the time | run `sudo bash scripts/linux/install.sh 06:30` again. It keeps the data, `.env` and config |
| Settings | `/opt/teleon-marketing-agent/config/config.yaml` and `.env` |

## What to expect

- Every day the recipients get the email *"Teleon market research - 2026-10-21"*, with:
  - the list of new articles, each with a summary and a link
  - the suggested posts
  - `teleon-research-<date>.xlsx` attached
- No email means nothing new was found that day. Set `email.send_when_empty: true` to get a short "nothing new" email anyway.
- A failed run sends *"run failed"* to the recipients when `notify_errors` is on. The files stay in `output/`, and `mktagent send-email` resends the latest one.
- `data/backups/` holds a database snapshot after each run, and the newest 14 are kept.
