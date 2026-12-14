#!/usr/bin/env bash
# Run the Zera WhatsApp journey demo on this Mac, connected to LipaChat.
#
#   scripts/wa-demo.sh            (from mobile_gateway/)
#
# Asks silently for the LipaChat API key and the sender number (the same ones Sales Hunter uses),
# keeps them in ~/.config/zera-wa-demo.env (mode 600, outside the repo), and starts the demo gateway
# on 127.0.0.1:8701. The key is never printed and never put on a command line.
# LipaChat has ONE inbound URL per number: pointing it here pauses Sales Hunter's inbound WhatsApp until
# you point it back. Copy Sales Hunter's current Inbound/Status URLs from the LipaChat dashboard FIRST.
set -euo pipefail
cd "$(dirname "$0")/.."
ENVF="$HOME/.config/zera-wa-demo.env"
mkdir -p "$(dirname "$ENVF")"
if [ ! -f "$ENVF" ]; then
  read -r -s -p "LipaChat API key: " KEY; echo
  [ -n "$KEY" ] || { echo "API key is required" >&2; exit 1; }
  read -r -p "WhatsApp sender number (digits with country code): " FROM
  FROM="${FROM//[^0-9]/}"
  [[ "$FROM" =~ ^[1-9][0-9]{7,14}$ ]] || { echo "Number must be digits with country code" >&2; exit 1; }
  umask 077
  printf 'LIPACHAT_API_KEY=%s\nLIPACHAT_FROM=%s\nWA_WEBHOOK_SECRET=%s\n' "$KEY" "$FROM" "$(openssl rand -hex 24)" > "$ENVF"
  echo "Saved to $ENVF"
fi
set -a; . "$ENVF"; set +a
VENV="$HOME/.cache/zera-wa-demo-venv"
if [ ! -x "$VENV/bin/python" ]; then
  python3.12 -m venv "$VENV" && "$VENV/bin/pip" install -q -r requirements-dev.txt
fi
echo
echo "1) Public address: in another terminal run   cloudflared tunnel --url http://127.0.0.1:8701"
echo "   (or any tunnel) and note the https://… address it prints."
echo "2) In the LipaChat dashboard set Inbound Webhook URL and Status Callback URL to that address plus the"
echo "   two paths printed below."
echo "3) To approve an application during the demo (staff login officer / secret):"
echo "   H=\"X-Staff-Authorization: Basic \$(printf 'officer:secret' | base64)\""
echo "   curl -s -H \"\$H\" localhost:8701/v1/admin/applications            # find the id"
echo "   curl -s -X POST -H \"\$H\" -H 'Content-Type: application/json' -d '{}' localhost:8701/v1/admin/applications/<id>/verify"
echo "   curl -s -X POST -H \"\$H\" -H 'Content-Type: application/json' -d '{}' localhost:8701/v1/admin/applications/<id>/approve"
echo
exec "$VENV/bin/python" -m tests.demo_whatsapp
