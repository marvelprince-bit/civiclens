#!/usr/bin/env bash
# Brings an existing CivicLens server up to the current design without touching keys or evidence: merges new default settings,
# installs the continuous investigation service (crawler, investigation, site, signed checkpoints) and the helper commands.
# Run by install.sh and civiclens-update; safe to run again.
set -euo pipefail
APP=/opt/civiclens; DATA=/var/lib/civiclens; ETC=/etc/civiclens; SRC=$APP/src
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
sudo -u civiclens "$APP/venv/bin/python" "$SRC/deploy/merge_settings.py" "$DATA/sources.json" "$SRC/deploy/server_defaults.json"
cat > /etc/systemd/system/civiclens-runner.service <<UNIT
[Unit]
Description=CivicLens investigator: discover and crawl public sources, investigate, verify, publish, rebuild the site, sign the history (every 10 minutes)
After=network-online.target civiclens-capture.service
Wants=network-online.target

[Service]
User=civiclens
Group=civiclens
EnvironmentFile=$ETC/civiclens.env
WorkingDirectory=$SRC
ExecStart=$APP/venv/bin/python $SRC/runner.py loop $DATA --every 600
Restart=always
RestartSec=30
Nice=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
UNIT
for f in civiclens-update civiclens-status civiclens-backup civiclens-acceptance; do
  [ -f "$SRC/deploy/$f" ] && install -m 755 "$SRC/deploy/$f" /usr/local/bin/$f
done
systemctl daemon-reload
systemctl enable --now civiclens-runner >/dev/null 2>&1
systemctl restart civiclens-runner
echo "investigator service: $(systemctl is-active civiclens-runner)"
