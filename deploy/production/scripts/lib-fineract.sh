#!/usr/bin/env bash
# Shared helpers for the production scripts that talk to Fineract through the public HTTPS endpoint
# (Caddy), exactly as a browser would. Source it after `cd deploy/production` and loading .env:
#   source "$(dirname "$0")/lib-fineract.sh"
#
# Provides:
#   fx_init                     sets $FX_BASE, $FX_TENANT and the curl TLS options ($FX_TLS)
#   fx_call AUTH METHOD PATH [JSON]   prints the body; returns 1 on non-2xx (body on stderr).
#                               Sends Fineract-Platform-TFA-Token when $FX_TFA is set.
#   fx_login USER               prompts for the password, signs in, and when Fineract two-factor
#                               authentication is on, e-mails a one-time code, prompts for it and
#                               sets $FX_TFA. Sets $FX_AUTH (Basic key) and $FX_USER_ID.
#   fx_logout                   invalidates the 2FA access token (best effort)
#   fx_json EXPR                reads JSON on stdin, prints a Python expression over it (`d`)
#   fx_b64 TEXT                 base64 without line wrapping
# Passwords and codes are read from the terminal and never written to disk or shown.

fx_init() {
  # FINERACT_SCRIPT_TENANT targets another tenant on the same stack (e.g. a second scheme), without
  # touching FINERACT_TENANT_ID, which names the tenant Fineract creates on first boot.
  FX_TENANT="${FINERACT_SCRIPT_TENANT:-${FINERACT_TENANT_ID:-default}}"
  FX_BASE="https://${DESK_DOMAIN}:${HTTPS_PORT:-443}/fineract-provider/api/v1"
  FX_TLS=(--resolve "${DESK_DOMAIN}:${HTTPS_PORT:-443}:127.0.0.1")
  FX_TFA="${FX_TFA:-}"
  if [[ "${CADDY_TLS:-internal}" == internal ]]; then
    FX_CA="$(mktemp)"
    # shellcheck disable=SC2064
    trap "rm -f '$FX_CA'" EXIT
    docker compose exec -T caddy cat /data/caddy/pki/authorities/local/root.crt < /dev/null > "$FX_CA"
    FX_TLS+=(--cacert "$FX_CA")
  fi
}

fx_json() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }
fx_b64() { printf '%s' "$1" | base64 | tr -d '\n'; }   # GNU base64 wraps long lines

fx_call() { # auth method path [json-body]
  local out code
  out="$(mktemp)"
  code="$(curl -sS "${FX_TLS[@]}" -o "$out" -w '%{http_code}' -X "$2" \
    -H "Fineract-Platform-TenantId: $FX_TENANT" -H 'Content-Type: application/json' \
    ${1:+-H "Authorization: Basic $1"} ${FX_TFA:+-H "Fineract-Platform-TFA-Token: $FX_TFA"} \
    ${4:+--data "$4"} "$FX_BASE$3")"
  if [[ "$code" != 2* ]]; then
    echo "HTTP $code on $2 $3: $(head -c 400 "$out")" >&2; rm -f "$out"; return 1
  fi
  cat "$out"; rm -f "$out"
}

fx_login() { # user
  local user="$1" pass login_out methods method code tfa_out
  read -rsp "Password for $user: " pass; echo
  login_out="$(curl -sS "${FX_TLS[@]}" -X POST -H "Fineract-Platform-TenantId: $FX_TENANT" \
    -H 'Content-Type: application/json' \
    --data "$(U="$user" P="$pass" python3 -c 'import os,json; print(json.dumps({"username":os.environ["U"],"password":os.environ["P"]}))')" \
    "$FX_BASE/authentication")"
  unset pass
  if ! printf '%s' "$login_out" | fx_json "d.get('authenticated', False)" 2>/dev/null | grep -q True; then
    echo "Login failed for $user." >&2; return 1
  fi
  FX_AUTH="$(printf '%s' "$login_out" | fx_json "d['base64EncodedAuthenticationKey']")"
  FX_USER_ID="$(printf '%s' "$login_out" | fx_json "d.get('userId', '')")"
  FX_TFA=""
  if printf '%s' "$login_out" | fx_json "d.get('isTwoFactorAuthenticationRequired', False)" | grep -q True; then
    methods="$(fx_call "$FX_AUTH" GET /twofactor)" || return 1
    method="$(printf '%s' "$methods" | fx_json "next((m['name'] for m in d if m['name']=='email'), d[0]['name'] if d else '')")"
    if [[ -z "$method" ]]; then
      echo "Two-factor is on but $user has no e-mail or mobile number for codes. Ask another admin to add one." >&2
      return 1
    fi
    fx_call "$FX_AUTH" POST "/twofactor?deliveryMethod=$method" > /dev/null || return 1
    read -rsp "One-time code sent by $method to $user: " code; echo
    tfa_out="$(fx_call "$FX_AUTH" POST "/twofactor/validate?token=$(python3 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.argv[1]))' "$code")")" \
      || { echo "The code was not accepted." >&2; return 1; }
    FX_TFA="$(printf '%s' "$tfa_out" | fx_json "d['token']")"
    echo "✓ two-factor verified"
  fi
}

fx_logout() {
  [[ -n "${FX_TFA:-}" ]] || return 0
  fx_call "$FX_AUTH" POST /twofactor/invalidate "{\"token\": \"$FX_TFA\"}" > /dev/null 2>&1 || true
  FX_TFA=""
}
