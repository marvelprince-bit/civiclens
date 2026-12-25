#!/usr/bin/env bash
# Brings an existing CivicLens server up to the current design without touching keys or evidence: merges new default settings,
# installs the continuous investigation service (crawler, investigation, site, signed checkpoints) and the helper commands.
# Run by install.sh and civiclens-update; safe to run again.
set -euo pipefail
APP=/opt/civiclens; DATA=/var/lib/civiclens; ETC=/etc/civiclens; SRC=$APP/src
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
# Reading PDFs needs these; servers installed before 25 Dec 2026 do not have them.
if ! command -v tesseract >/dev/null || ! command -v pdftoppm >/dev/null; then
  (apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -y -q tesseract-ocr poppler-utils) >/tmp/civiclens-apt.log 2>&1 \
    && echo "PDF reading tools: installed" || echo "WARNING: PDF reading tools could not be installed (see /tmp/civiclens-apt.log); PDFs stay unread until they are"
fi
"$APP/venv/bin/python" -c "import cv2" 2>/dev/null || "$APP/venv/bin/pip" install -q opencv-python-headless || echo "WARNING: opencv could not be installed; scanned PDFs stay unread"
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
