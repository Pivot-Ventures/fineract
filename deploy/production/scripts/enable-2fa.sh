#!/usr/bin/env bash
# Turn on multi-factor authentication for every Desk / Fineract staff user (scope §7: MFA for administrators).
#
# Fineract's built-in two-factor module e-mails (or texts) a one-time code after the password; Desk
# then sends the resulting access token as Fineract-Platform-TFA-Token on every call. This script:
#   1. configures Fineract's outgoing e-mail (PUT /externalservice/SMTP) from FINERACT_SMTP_* in .env
#   2. checks that you (the admin running it) and the other users have an e-mail address — a user
#      without one cannot receive codes and is locked out of Desk once 2FA is on
#   3. sets FINERACT_2FA_ENABLED=true in .env and restarts Fineract
#   4. signs in again with a one-time code (proves delivery works) and sets the 2FA options:
#      6-digit codes valid 5 minutes, access token valid 12 h (the Desk absolute session), 24 h extended
#   5. lists users who still cannot receive codes
# Service users: only the member gateway's user is exempt (BYPASS_TWOFACTOR, scripts/create-gateway-user.sh).
# Run it again at any time to re-apply the settings (it then skips the restart).
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source ./.env; set +a
# shellcheck source=lib-fineract.sh
source ./scripts/lib-fineract.sh
fx_init

brand="${FINERACT_TENANT_NAME:-Pivot SACCO}"
: "${FINERACT_SMTP_HOST:?set FINERACT_SMTP_HOST (and FINERACT_SMTP_*) in .env first}"

read -rp "Admin username: " admin
fx_login "$admin" || exit 1
trap 'fx_logout; rm -f "${FX_CA:-}"' EXIT

# 1. Outgoing e-mail for OTP codes.
smtp_body="$(python3 -c 'import os,json; e=os.environ; print(json.dumps({
  "host": e["FINERACT_SMTP_HOST"], "port": e.get("FINERACT_SMTP_PORT") or "587",
  "username": e.get("FINERACT_SMTP_USER", ""), "password": e.get("FINERACT_SMTP_PASSWORD", ""),
  "useTLS": (e.get("FINERACT_SMTP_TLS") or "true").lower() == "true",
  "fromEmail": e.get("FINERACT_SMTP_FROM", ""), "fromName": e.get("FINERACT_SMTP_FROM_NAME") or e.get("FINERACT_TENANT_NAME", "SACCO")}))')"
fx_call "$FX_AUTH" PUT /externalservice/SMTP "$smtp_body" > /dev/null
echo "✓ Fineract e-mail (SMTP) configured: ${FINERACT_SMTP_HOST}"

# 2. Who can receive codes?
users="$(fx_call "$FX_AUTH" GET /users)"
me_email="$(printf '%s' "$users" | fx_json "next((u.get('email') or '' for u in d if u['username']=='$admin'), '')")"
if [[ -z "$me_email" ]]; then
  echo "Your user ($admin) has no e-mail address. Add one in Desk → Users first, or you will be locked out." >&2
  exit 1
fi

# 3. Switch the module on (needs a Fineract restart: the 2FA endpoints only exist when it is on).
if [[ "${FINERACT_2FA_ENABLED:-false}" != true ]]; then
  read -rp "Enable two-factor for ALL staff now and restart Fineract (about 3 minutes)? [y/N] " yn
  [[ "$yn" == [yY] ]] || { echo "Stopped before enabling."; exit 0; }
  python3 - <<'PY'
import re
p = ".env"
s = open(p).read()
s = re.sub(r"(?m)^FINERACT_2FA_ENABLED=.*$", "FINERACT_2FA_ENABLED=true", s) if "FINERACT_2FA_ENABLED=" in s else s + "\nFINERACT_2FA_ENABLED=true\n"
open(p, "w").write(s)
PY
  docker compose up -d fineract
  echo -n "Waiting for Fineract"
  for _ in $(seq 1 60); do
    [[ "$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q fineract)")" == healthy ]] && break
    echo -n "."; sleep 5
  done
  echo
  docker compose up -d gateway caddy > /dev/null
  echo "✓ FINERACT_2FA_ENABLED=true; sign in again with a one-time code"
  fx_login "$admin" || exit 1
fi

# 4. 2FA options (only reachable with a valid 2FA token).
tfa_body="$(B="$brand" python3 -c 'import os,json; b=os.environ["B"]; e=os.environ; print(json.dumps({
  "otp-delivery-email-enable": True,
  "otp-delivery-email-subject": b + " Desk sign-in code",
  "otp-delivery-email-body": "Hello {{username}},\n\nYour " + b + " Desk sign-in code is {{token}}. It expires in 5 minutes.\nIf you did not try to sign in, tell your administrator immediately.",
  "otp-delivery-sms-enable": bool(e.get("FINERACT_2FA_SMS_PROVIDER_ID")),
  **({"otp-delivery-sms-provider": int(e["FINERACT_2FA_SMS_PROVIDER_ID"])} if e.get("FINERACT_2FA_SMS_PROVIDER_ID") else {}),
  "otp-delivery-sms-text": b + " Desk code: {{token}} (valid 5 min).",
  "otp-token-live-time": 300, "otp-token-length": 6,
  "access-token-live-time": 43200, "access-token-live-time-extended": 86400}))')"
fx_call "$FX_AUTH" PUT /twofactor/configure "$tfa_body" > /dev/null
echo "✓ two-factor options set (6-digit e-mail codes, 5 min; access token 12 h)"

# 5. Users who cannot receive codes (no e-mail). The gateway service user is exempt by permission.
missing="$(fx_call "$FX_AUTH" GET /users | fx_json "'\n'.join(u['username'] for u in d if not u.get('email') and u['username'] not in ('${GATEWAY_FINERACT_USER:-mobile-gateway}',))")"
if [[ -n "$missing" ]]; then
  echo "These users have no e-mail address and cannot sign in to Desk until one is added:"
  printf '  - %s\n' $missing
else
  echo "✓ every staff user has an e-mail address"
fi
echo "Done. Make sure the gateway user holds BYPASS_TWOFACTOR: re-run scripts/create-gateway-user.sh if it was created earlier."
