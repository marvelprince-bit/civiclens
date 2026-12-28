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
MemoryMax=60%
OOMPolicy=continue
Nice=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
UNIT
# The INEC collector runs beside the investigator, so a slow investigation never delays INEC's uploads. Its browser is installed once.
export PLAYWRIGHT_BROWSERS_PATH=$APP/browsers
"$APP/venv/bin/pip" install -q "pillow>=11.3" pillow-heif
# Reading PDFs needs these.
if ! command -v tesseract >/dev/null || ! command -v pdftoppm >/dev/null; then
  (apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -y -q tesseract-ocr poppler-utils) >/tmp/civiclens-apt.log 2>&1 \
    && echo "PDF reading tools: installed" || echo "WARNING: PDF reading tools could not be installed (see /tmp/civiclens-apt.log); scanned PDFs stay unread until they are"
fi
"$APP/venv/bin/python" -c "import cv2" 2>/dev/null || "$APP/venv/bin/pip" install -q opencv-python-headless || echo "WARNING: opencv could not be installed; scanned PDFs stay unread"
"$APP/venv/bin/python" -c 'import playwright' 2>/dev/null || "$APP/venv/bin/pip" install -q playwright
if "$APP/venv/bin/python" -m playwright install --with-deps chromium >/tmp/civiclens-browser.log 2>&1; then chmod -R a+rX "$APP/browsers"; echo "INEC collector browser: installed"
else echo "INEC collector browser: INSTALL FAILED (see /tmp/civiclens-browser.log). Everything else runs; INEC lists would have to be saved by hand."; fi
cat > /etc/systemd/system/civiclens-inec.service <<UNIT
[Unit]
Description=CivicLens INEC collector: opens INEC's public result pages and files every ward's list and form
After=network-online.target civiclens-capture.service
Wants=network-online.target

[Service]
User=civiclens
Group=civiclens
Environment=PLAYWRIGHT_BROWSERS_PATH=$APP/browsers
Environment=HOME=/tmp
WorkingDirectory=$SRC
ExecStart=$APP/venv/bin/python $SRC/irev_auto.py run $DATA
Restart=on-failure
RestartSec=60
Nice=5
MemoryMax=2G
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
UNIT
# The broadcast listener records and reads live collation broadcasts on election days. It sleeps until channels are listed and switched on (settings: broadcast).
command -v ffmpeg >/dev/null || (apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -y -q ffmpeg) >/tmp/civiclens-ffmpeg.log 2>&1 || echo "WARNING: ffmpeg could not be installed; broadcasts cannot be recorded"
cat > /etc/systemd/system/civiclens-listener.service <<UNIT
[Unit]
Description=CivicLens broadcast listener: records live collation broadcasts and writes down the announced figures
After=network-online.target civiclens-capture.service
Wants=network-online.target

[Service]
User=civiclens
Group=civiclens
EnvironmentFile=$ETC/civiclens.env
WorkingDirectory=$SRC
ExecStart=$APP/venv/bin/python $SRC/broadcast.py run $DATA
Restart=always
RestartSec=15
MemoryMax=1G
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
systemctl try-restart civiclens-autoread civiclens-agents
systemctl enable --now civiclens-runner >/dev/null 2>&1
systemctl restart civiclens-runner
systemctl enable --now civiclens-inec >/dev/null 2>&1 || true
systemctl restart civiclens-inec || true
systemctl enable --now civiclens-listener >/dev/null 2>&1 || true
systemctl restart civiclens-listener || true
echo "investigator service: $(systemctl is-active civiclens-runner)"
echo "INEC collector service: $(systemctl is-active civiclens-inec || true)"
echo "broadcast listener service: $(systemctl is-active civiclens-listener || true)"
