#!/usr/bin/env bash
# Reads a folder of form images with the configured models and prints a plain-language result. Run with sudo.
# Usage: formcheck.sh [FOLDER]
set -uo pipefail
APP=/opt/civiclens; DATA=/var/lib/civiclens; FOLDER="${1:-/tmp/ec8a-sample-forms}"
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
[ -d "$FOLDER" ] || { echo "The form folder $FOLDER is not on the server (it is cleared when the server restarts). Copy the forms again."; exit 1; }
set -a; . /etc/civiclens/civiclens.env; set +a
AC() { runuser -u civiclens -- env PYTHONPATH="$APP/src" "$APP/venv/bin/python" "$APP/src/autocheck.py" "$DATA" "$@"; }
echo "== Which AI models answer"; AC probe
echo; echo "== Reading the forms (a few minutes, please wait)"
START=$(date +%s)
AC run "$FOLDER" --workers 1 >/tmp/civiclens-formcheck.log 2>&1
[ -f "$DATA/ai_autocheck.json" ] && [ "$(stat -c %Y "$DATA/ai_autocheck.json")" -ge "$START" ] || { echo "The check did not finish:"; tail -15 /tmp/civiclens-formcheck.log; exit 1; }
python3 "$APP/src/deploy/formcheck_report.py" "$DATA/ai_autocheck.json"
if [ "$?" -ne 0 ]; then exit 1; fi
echo; echo "== What it used today"; runuser -u civiclens -- "$APP/venv/bin/python" "$APP/src/spend.py" "$DATA" --days 1; echo
runuser -u civiclens -- env PYTHONPATH="$APP/src" "$APP/venv/bin/python" -c '
import ai_reader, autocheck, sys
sample = autocheck.status(sys.argv[1])
gate = ai_reader.gate_status(sys.argv[1])
print("Automatic sample check:", "PASS" if sample.get("passed") else "NOT PASSED")
print("Publication accuracy gate:", "PASS" if gate.get("passed") else "NOT PASSED")
print(gate.get("reason") or gate.get("basis") or "See the benchmark report.")
print("Reader agreement alone is not proof of accuracy.")
' "$DATA"
