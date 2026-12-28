#!/usr/bin/env bash
# CivicLens server install. Ubuntu 22.04 or 24.04, run as root:
#   curl -fsSL https://raw.githubusercontent.com/OWNER/civiclens/main/deploy/install.sh | sudo bash -s -- [DOMAIN] [REPO_URL]
# DOMAIN: your domain pointed at this server (A record). Without one, <server-ip>.sslip.io is used.
# Keeps keys and evidence. Release-managed AI providers replace old settings.
set -euo pipefail

DOMAIN="${1:-}"
REPO="${2:-https://github.com/marvelprince-bit/civiclens.git}"
BRANCH="${CIVICLENS_BRANCH:-main}"
APP=/opt/civiclens
DATA=/var/lib/civiclens
ETC=/etc/civiclens
PORT=8090

[ "$(id -u)" = 0 ] || { echo "Run as root (sudo)."; exit 1; }
. /etc/os-release
case "$ID" in ubuntu|debian) ;; *) echo "Ubuntu or Debian only."; exit 1;; esac

echo "== packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q python3 python3-venv python3-pip git curl ufw ca-certificates debian-keyring debian-archive-keyring apt-transport-https gnupg openssl poppler-utils tesseract-ocr
if ! command -v caddy >/dev/null; then
  if ! apt-get install -y -q caddy 2>/dev/null; then
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -q && apt-get install -y -q caddy
  fi
fi

echo "== user and folders"
id civiclens >/dev/null 2>&1 || useradd --system --home "$DATA" --shell /usr/sbin/nologin civiclens
install -d -m 755 "$APP"
install -d -m 750 -o civiclens -g civiclens "$DATA"
install -d -m 700 "$ETC"

echo "== code"
if [ -d "$APP/src/.git" ]; then git -C "$APP/src" fetch -q origin "$BRANCH" && git -C "$APP/src" reset -q --hard "origin/$BRANCH"
else git clone -q --branch "$BRANCH" "$REPO" "$APP/src"; fi
[ -d "$APP/venv" ] || python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install -q --upgrade pip
"$APP/venv/bin/pip" install -q cryptography "pillow>=11.3" pillow-heif numpy playwright

echo "== domain"
if [ -z "$DOMAIN" ]; then
  IP="$(curl -fsS https://api.ipify.org || hostname -I | awk '{print $1}')"
  DOMAIN="$(echo "$IP" | tr . -).sslip.io"
fi
echo "$DOMAIN" > "$ETC/domain"

echo "== keys (generated once, kept only in $ETC/civiclens.env, readable by root only)"
WITNESS_PRIV=""
if [ ! -f "$ETC/civiclens.env" ]; then
  umask 077
  read -r WITNESS_PRIV WITNESS_PUB < <("$APP/venv/bin/python" -c "import sys; sys.path.insert(0,'$APP/src'); import witness; a,b=witness.keygen(); print(a,b)")
  {
    echo "CIVICLENS_RECEIPT_KEY=$(openssl rand -hex 32)"
    echo "CIVICLENS_SIGNING_KEY=$(openssl rand -hex 32)"
    echo "CIVICLENS_WITNESS_PUBLIC_KEY=$WITNESS_PUB"
  } > "$ETC/civiclens.env"
  chmod 600 "$ETC/civiclens.env"
fi

echo "== settings"
if [ ! -f "$DATA/sources.json" ]; then
  cat > "$DATA/sources.json" <<JSON
{"publisher": "CivicLens", "sources": [],
 "capture": {"elections": {"pres2027": "Presidential (16 Jan 2027)", "sen2027": "Senate (16 Jan 2027)", "rep2027": "House of Representatives (16 Jan 2027)", "gov2027": "Governorship (6 Feb 2027)", "sha2027": "State House of Assembly (6 Feb 2027)"},
             "trust_proxy": true}}
JSON
  chown civiclens:civiclens "$DATA/sources.json"
fi

echo "== service"
cat > /etc/systemd/system/civiclens-capture.service <<UNIT
[Unit]
Description=CivicLens capture server
After=network-online.target
Wants=network-online.target

[Service]
User=civiclens
Group=civiclens
EnvironmentFile=$ETC/civiclens.env
WorkingDirectory=$APP/src
ExecStart=$APP/venv/bin/python $APP/src/capture.py serve $DATA --host 127.0.0.1 --port $PORT
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA
ProtectKernelTunables=true
ProtectControlGroups=true
RestrictSUIDSGID=true
LockPersonality=true

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/caddy/Caddyfile <<CADDY
$DOMAIN {
	encode gzip
	request_body {
		max_size 300MB
	}
	header {
		Strict-Transport-Security "max-age=31536000"
		-Server
	}
	reverse_proxy 127.0.0.1:$PORT
}
CADDY

cat > /etc/systemd/system/civiclens-agents.service <<UNIT
[Unit]
Description=CivicLens agents: cross-checks, collation bounds, challenges, image checks, news figures, coverage, tribunal packs, bulletin, broadcast
After=civiclens-capture.service

[Service]
User=civiclens
Group=civiclens
EnvironmentFile=$ETC/civiclens.env
WorkingDirectory=$APP/src
ExecStart=$APP/venv/bin/python $APP/src/agents.py run $DATA --every 30
Restart=always
RestartSec=10
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/civiclens-autoread.service <<UNIT
[Unit]
Description=CivicLens election mode: AI reads every captured result form
After=civiclens-capture.service

[Service]
User=civiclens
Group=civiclens
EnvironmentFile=$ETC/civiclens.env
WorkingDirectory=$APP/src
ExecStart=$APP/venv/bin/python $APP/src/autoread.py run $DATA --every 20
Restart=always
RestartSec=10
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
UNIT

install -m 755 "$APP/src/deploy/civiclens-update" /usr/local/bin/civiclens-update
install -m 755 "$APP/src/deploy/civiclens-status" /usr/local/bin/civiclens-status
install -m 755 "$APP/src/deploy/civiclens-backup" /usr/local/bin/civiclens-backup
install -m 755 "$APP/src/deploy/civiclens-history" /usr/local/bin/civiclens-history
cat > /etc/systemd/system/civiclens-backup.service <<UNIT
[Unit]
Description=CivicLens daily backup
[Service]
Type=oneshot
ExecStart=/usr/local/bin/civiclens-backup
UNIT
cat > /etc/systemd/system/civiclens-backup.timer <<UNIT
[Unit]
Description=CivicLens daily backup
[Timer]
OnCalendar=*-*-* 03:30:00
Persistent=true
[Install]
WantedBy=timers.target
UNIT

echo "== firewall"
if [ -f /etc/iptables/rules.v4 ] && grep -q "InstanceServices" /etc/iptables/rules.v4; then
  # Oracle Cloud images: the firewall is iptables saved in rules.v4; Oracle says not to enable ufw there. Open 80 and 443 above the reject rule.
  for p in 80 443; do
    iptables -C INPUT -p tcp --dport $p -j ACCEPT 2>/dev/null || iptables -I INPUT 5 -p tcp -m state --state NEW --dport $p -j ACCEPT
  done
  netfilter-persistent save >/dev/null 2>&1 || iptables-save > /etc/iptables/rules.v4
  echo "Oracle Cloud: opened ports 80 and 443 on the server. Also add them to the subnet's security list in the Oracle console."
else
  ufw allow OpenSSH >/dev/null
  ufw allow 80/tcp >/dev/null
  ufw allow 443/tcp >/dev/null
  ufw --force enable >/dev/null
fi

echo "== checks before start"
echo "selfcheck: $(sudo -u civiclens "$APP/venv/bin/python" "$APP/src/investigator.py" selfcheck | grep -c MISSING) files missing"
( cd "$APP/src" && sudo -u civiclens HOME=/tmp "$APP/venv/bin/python" -m unittest -q test_capture test_tribunal test_ai_reader test_read_recovery test_savings test_agents test_rla test_tabulate test_forensics test_record test_sheets test_refset test_investigate test_home test_election_data test_livefeed test_figbind test_reported_totals test_twin test_irev test_irev_auto test_earlywarning test_named test_named_cases test_rigger test_partners test_listener test_human_queue test_ladder test_broadcast test_health 2>&1 | tail -1 )

systemctl daemon-reload
systemctl enable --now civiclens-capture civiclens-autoread civiclens-agents civiclens-backup.timer
systemctl restart caddy
bash "$APP/src/deploy/refresh.sh"
sleep 3
systemctl is-active --quiet civiclens-capture && echo "capture server: running" || { echo "capture server failed:"; journalctl -u civiclens-capture -n 30 --no-pager; exit 1; }

echo
echo "============================================================"
echo " CivicLens is live at:  https://$DOMAIN"
echo " (the HTTPS certificate can take a minute on first visit)"
echo " Receipt public key:    $(curl -fsS http://127.0.0.1:$PORT/api/receipt-key | sed 's/.*"public_key": "\([0-9a-f]*\)".*/\1/')"
echo " Update:  sudo civiclens-update      Status:  sudo civiclens-status"
if [ -n "$WITNESS_PRIV" ]; then
  echo
  echo " WITNESS PRIVATE KEY. Shown ONCE and NOT stored on this server."
  echo " Save it now somewhere safe and offline (password manager). Without it no witness can ever be contacted:"
  echo "   $WITNESS_PRIV"
fi
echo "============================================================"
