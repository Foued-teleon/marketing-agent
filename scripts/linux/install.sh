#!/usr/bin/env bash
# Installs the agent on a Linux VM (Ubuntu / Debian / RHEL) as a systemd timer: one run every day,
# then the spreadsheet is emailed. Run from the project folder:
#     sudo bash scripts/linux/install.sh [HH:MM]          (default 02:00, in the VM's time zone)
# Safe to run again (updates the code and keeps data/, output/, .env and config/).
set -euo pipefail

TIME="${1:-02:00}"
[[ "$TIME" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] || { echo "time must look like 02:00"; exit 1; }
SRC="$(cd "$(dirname "$0")/../.." && pwd)"
APP=/opt/teleon-marketing-agent
USER_NAME=mktagent

command -v python3 >/dev/null || { echo "install python3 (3.11+) first, e.g. apt install python3 python3-venv"; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "python 3.11+ is required"; exit 1; }

id "$USER_NAME" >/dev/null 2>&1 || useradd --system --home-dir "$APP" --shell /usr/sbin/nologin "$USER_NAME"
mkdir -p "$APP"
# Code and default config; never overwrite the server's .env, config, data or spreadsheets.
cp -r "$SRC/src" "$SRC/pyproject.toml" "$SRC/README.md" "$APP/"
mkdir -p "$APP/config" "$APP/data" "$APP/output"
for f in config.yaml brand.yaml config.example.yaml brand.example.yaml; do
    [[ -f "$APP/config/$f" || ! -f "$SRC/config/$f" ]] || cp "$SRC/config/$f" "$APP/config/$f"
done
[[ -f "$APP/config/config.yaml" ]] || cp "$APP/config/config.example.yaml" "$APP/config/config.yaml"
[[ -f "$APP/config/brand.yaml" ]] || cp "$APP/config/brand.example.yaml" "$APP/config/brand.yaml"
if [[ ! -f "$APP/.env" ]]; then
    cp "$SRC/.env.example" "$APP/.env"
    echo "created $APP/.env - fill in AWS_BEARER_TOKEN_BEDROCK and SMTP_* / EMAIL_TO"
fi
chmod 600 "$APP/.env"

[[ -x "$APP/.venv/bin/python" ]] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install --quiet --upgrade pip
"$APP/.venv/bin/pip" install --quiet "$APP"
chown -R "$USER_NAME:$USER_NAME" "$APP"

cat > /etc/systemd/system/teleon-marketing.service <<EOF
[Unit]
Description=Teleon marketing agent: research, summaries, posts, spreadsheet by email
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=$USER_NAME
WorkingDirectory=$APP
Environment=MKT_NOTIFY=off MKT_WINTASKS=off
ExecStart=$APP/.venv/bin/python -m mktagent run
TimeoutStartSec=2h
# Hardening: the agent only needs its own folder and the network.
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=$APP/data $APP/output
EOF

cat > /etc/systemd/system/teleon-marketing.timer <<EOF
[Unit]
Description=Run the Teleon marketing agent every day at $TIME

[Timer]
OnCalendar=*-*-* $TIME:00
# If the VM was off at that time, run as soon as it is back.
Persistent=true
RandomizedDelaySec=120

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now teleon-marketing.timer
echo
echo "Installed in $APP. Next run:"
systemctl list-timers teleon-marketing.timer --no-pager | sed -n 1,2p
echo
echo "Health check:  sudo -u $USER_NAME $APP/.venv/bin/python -m mktagent doctor   (run it from $APP)"
echo "Run now:       sudo systemctl start teleon-marketing.service"
echo "Logs:          journalctl -u teleon-marketing.service -n 100"
