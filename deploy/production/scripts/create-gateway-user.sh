#!/usr/bin/env bash
# Create (or rotate) the Fineract service user the member gateway uses, with only the permissions
# it needs, and store its password in .env. Run once after harden-tenant.sh, then again whenever
# you want to rotate the password. The password is generated here and never shown.
#
# Permissions: read clients / savings / loans, and create account transfers (member-to-member
# transfers and loan repayments from savings). For the Zera Scheme modules it also creates and
# activates members and their accounts, posts provider-verified payments and undoes postings that
# two staff approved; each is listed below with the module that needs it. No withdrawals, no
# loans, no user/role/config admin.
# Plus:
#   BYPASS_TWOFACTOR      the gateway is a machine user: it cannot receive one-time codes, so it is
#                         exempt from Fineract staff 2FA. Grant this to NO other user or role.
#   READ_m_member_profile read the member-profile datatable (referral-source analytics, member
#                         card). Granted only once the datatable exists (deploy/finance/zera).
# Works with Fineract two-factor on: the admin signs in with an e-mailed one-time code.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source ./.env; set +a
# shellcheck source=lib-fineract.sh
source ./scripts/lib-fineract.sh
fx_init
tenant="$FX_TENANT"
gw_user="${GATEWAY_FINERACT_USER:-mobile-gateway}"
role_name="Mobile Gateway"
# Base: member banking (Pivosacc app).
perms=(READ_CLIENT READ_SAVINGSACCOUNT READ_LOAN CREATE_ACCOUNTTRANSFER READ_ACCOUNTTRANSFER BYPASS_TWOFACTOR)
# Zera Scheme modules (docs/zera/PLATFORM.md). Each line names the module that needs it.
perms+=(
  # registration: self-registration creates a pending client, its ID, next of kin, documents; staff
  # approval (decided by a Desk user, executed by the gateway) activates it and opens its accounts.
  # Keep CREATE_CLIENT out of maker-checker for this role, or self-registration stalls.
  CREATE_CLIENT UPDATE_CLIENT ACTIVATE_CLIENT REJECT_CLIENT CREATE_CLIENTNOTE
  READ_CLIENTIDENTIFIER CREATE_CLIENTIDENTIFIER READ_FAMILYMEMBERS CREATE_FAMILYMEMBERS UPDATE_FAMILYMEMBERS
  CREATE_DOCUMENT READ_DOCUMENT READ_CODEVALUE
  CREATE_SAVINGSACCOUNT APPROVE_SAVINGSACCOUNT ACTIVATE_SAVINGSACCOUNT CREATE_SHAREACCOUNT
  # payments: post verified money (deposits, fee charges, share purchases)
  DEPOSIT_SAVINGSACCOUNT READ_CLIENTCHARGE CREATE_CLIENTCHARGE PAY_CLIENTCHARGE
  APPROVE_SHAREACCOUNT ACTIVATE_SHAREACCOUNT APPLYADDITIONALSHARES_SHAREACCOUNT APPROVEADDITIONALSHARES_SHAREACCOUNT
  # reconciliation: undo a wrong posting once two staff approved it in Desk
  UNDOTRANSACTION_SAVINGSACCOUNT UNDOTRANSACTION_CLIENT
  # obligations / finance dashboard
  READ_GLACCOUNT READ_JOURNALENTRY
  # institutions and informal groups
  READ_GROUP CREATE_GROUP UPDATE_GROUP ACTIVATE_GROUP
)
# Scheme datatables (deploy/finance/zera/apply_datatables.py). Granted only once they exist.
optional_perms=()
for t in m_member_profile m_member_status m_guardian_link m_institution_profile m_signatory m_beneficial_owner \
         m_group_profile m_group_signatory; do
  optional_perms+=("READ_$t" "CREATE_$t" "UPDATE_$t")
done

base="$FX_BASE"
curl_tls=("${FX_TLS[@]}")
call() { # auth method path [json-body] -> prints body; returns 1 on non-2xx (body on stderr)
  # The admin's 2FA token only belongs to the admin's own key; never send it with another user's.
  if [[ "$1" == "${auth:-}" ]]; then fx_call "$@"; else FX_TFA="" fx_call "$@"; fi
}
json() { fx_json "$1"; }
b64() { fx_b64 "$1"; }
random_password() {
  python3 -c 'import secrets,string
s=string.ascii_letters+string.digits+"!#%*+-=?@^_"
while True:
    p="".join(secrets.choice(s) for _ in range(32))
    if any(c.isupper() for c in p) and any(c.islower() for c in p) and any(c.isdigit() for c in p) and any(not c.isalnum() for c in p) and all(a!=b for a,b in zip(p,p[1:])):
        print(p); break'
}

read -rp "Admin username: " admin
fx_login "$admin" || exit 1
auth="$FX_AUTH"
trap 'fx_logout; rm -f "${FX_CA:-}"' EXIT
call "$auth" GET /users > /dev/null || { echo "Login failed." >&2; exit 1; }

known_perms="$(call "$auth" GET /permissions | json "' '.join(p['code'] for p in d)")"
for p in "${optional_perms[@]}"; do
  if [[ " $known_perms " == *" $p "* ]]; then perms+=("$p"); else echo "• $p not granted (permission does not exist yet)"; fi
done

role_id="$(call "$auth" GET /roles | json "next((r['id'] for r in d if r['name']=='$role_name'), '')")"
if [[ -z "$role_id" ]]; then
  role_id="$(call "$auth" POST /roles "{\"name\":\"$role_name\",\"description\":\"Member gateway service account (Pivosacc app)\"}" | json "d['resourceId']")"
  echo "✓ role '$role_name' created"
fi
body="$(python3 -c 'import json,sys; print(json.dumps({"permissions": {p: True for p in sys.argv[1:]}}))' "${perms[@]}")"
call "$auth" PUT "/roles/$role_id/permissions" "$body" > /dev/null
echo "✓ role permissions: ${perms[*]}"

p1="$(random_password)"
pw_body() { P="$1" python3 -c 'import os,json; p=os.environ["P"]; print(json.dumps({"password":p,"repeatPassword":p}))'; }
user_id="$(call "$auth" GET /users | json "next((u['id'] for u in d if u['username']=='$gw_user'), '')")"
if [[ -z "$user_id" ]]; then
  body="$(P="$p1" U="$gw_user" R="$role_id" python3 -c 'import os,json; print(json.dumps({
    "username": os.environ["U"], "firstname": "Mobile", "lastname": "Gateway", "officeId": 1,
    "roles": [int(os.environ["R"])], "sendPasswordToEmail": False, "passwordNeverExpires": True,
    "password": os.environ["P"], "repeatPassword": os.environ["P"]}))')"
  user_id="$(call "$auth" POST /users "$body" | json "d['resourceId']")"
  echo "✓ user '$gw_user' created"
else
  call "$auth" PUT "/users/$user_id" "$(pw_body "$p1")" > /dev/null
  echo "✓ user '$gw_user' password rotated"
fi

# With force-password-reset-on-first-login on, Fineract makes the new password provisional: the
# user must replace it once, using its own credentials.
final="$p1"
login_out="$(curl -sS "${curl_tls[@]}" -X POST -H "Fineract-Platform-TenantId: $tenant" -H 'Content-Type: application/json' \
  --data "$(P="$p1" U="$gw_user" python3 -c 'import os,json; print(json.dumps({"username":os.environ["U"],"password":os.environ["P"]}))')" \
  "$base/authentication")"
if printf '%s' "$login_out" | json "d.get('shouldRenewPassword', False)" | grep -q True; then
  key="$(printf '%s' "$login_out" | json "d['base64EncodedAuthenticationKey']")"
  final="$(random_password)"
  # Its own change-password command: Fineract 1.16 refuses PUT /users/{id} while a reset is pending.
  call "$key" POST "/users/$user_id/pwd" "$(pw_body "$final")" > /dev/null
  echo "✓ first-login password renewal done"
fi
call "$(b64 "$gw_user:$final")" GET "/clients?limit=1" > /dev/null || { echo "The new user cannot read clients — check the role." >&2; exit 1; }

P="$final" python3 - <<'PY'
import os, re
p = ".env"
s = open(p).read()
line = "GATEWAY_FINERACT_PASSWORD=" + os.environ["P"]
s = re.sub(r"(?m)^GATEWAY_FINERACT_PASSWORD=.*$", line.replace("\\", "\\\\"), s) if "GATEWAY_FINERACT_PASSWORD=" in s else s + "\n" + line + "\n"
open(p, "w").write(s)
PY
echo "✓ password stored in .env"
docker compose up -d gateway
echo "Done. The gateway now signs in to Fineract as '$gw_user'."
