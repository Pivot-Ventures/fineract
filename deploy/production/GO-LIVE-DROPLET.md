# Go-live runbook: one DigitalOcean droplet, Pivot SACCO + Zera Covenant Scheme

Ordered steps for a fresh droplet. Each command runs in `/opt/pivot-sacco/deploy/production` unless
another folder is given. The README in this folder explains each piece in depth; this is the order.
Rehearsed on the local staging stack on 2026-12-14 (two tenants, `default` and `zera`).

## 0. Droplet

| Item | Value |
|---|---|
| Size | 8 GB / 4 vCPU for production. 4 GB / 2 vCPU works for staging only with `FINERACT_HEAP=1g` and `FINERACT_MEM_LIMIT=1500m` in `.env`. 1–2 GB cannot run Fineract. |
| Disk | 50 GB or more, plus DigitalOcean backups or snapshots |
| OS | Ubuntu LTS with Docker Engine and the compose plugin |
| Firewall | 80 and 443 open to the world; 22 only from the admins' IPs. Nothing else (Postgres, Fineract, gateway are never published). |
| DNS | An A record for the Desk domain pointing at the droplet before step 3 (Let's Encrypt needs it) |
| Data residency | DigitalOcean has no Ugandan region. Real member data abroad needs sign-off under the Data Protection and Privacy Act 2019 (`docs/zera/data-protection.md`). Test data is fine. |

## 1. Code and images

```bash
git clone <repo> /opt/pivot-sacco && cd /opt/pivot-sacco && git checkout feature/pivosacc-mobile
```

Fineract image: build it (`./gradlew :fineract-provider:jibBuildTar`, then `docker load`) or load a
tested image, then pin it in `.env` (`FINERACT_IMAGE=...@sha256:...`). The gateway, alerts and
monitor images build from the repository during `docker compose up`.

Member web app: Flutter is not needed on the server. Build on a workstation and copy the output:

```bash
mobile_flutter/scripts/build-web.sh                 # Zera brand; BRAND=pivot for Pivot
rsync -a deploy/production/member-web/ root@<droplet>:/opt/pivot-sacco/deploy/production/member-web/
```

## 2. Settings

```bash
./scripts/gen-secrets.sh                            # writes .env (mode 600) with random secrets
```

Edit `.env`:
- `DESK_DOMAIN` = the DNS name; `CADDY_TLS` = an e-mail address (Let's Encrypt); `HTTP_PORT=80`, `HTTPS_PORT=443`.
- `FINERACT_IMAGE` pinned; on a 4 GB droplet `FINERACT_HEAP=1g`, `FINERACT_MEM_LIMIT=1500m`.
- `FINERACT_2FA_ENABLED=false` for now (step 8 turns it on).
- `GATEWAY_TENANT_ID=zera` if the member app on this server is Zera's (one gateway serves one tenant).
- `BACKUP_DIR`, `BACKUP_AGE_RECIPIENT` (step 7).

**Copy `.env` into the password manager now.** The databases are created with these secrets.

## 3. Start and harden the default tenant (Pivot SACCO)

```bash
docker compose up -d && docker compose ps            # first boot 2–4 min until fineract is healthy
./scripts/harden-tenant.sh                           # replaces the default mifos password
```

## 4. Zera tenant

```bash
./scripts/add-tenant.sh zera "Zera Covenant Scheme" # database + tenant row, restarts Fineract
FINERACT_SCRIPT_TENANT=zera ./scripts/harden-tenant.sh
cd ../finance/zera
python3 apply_zera.py --tenant zera --url https://$DESK_DOMAIN/fineract-provider/api/v1 --user mifos --dry-run
python3 apply_zera.py --tenant zera --url https://$DESK_DOMAIN/fineract-provider/api/v1 --user mifos --scheme-out scheme-fragment.json
python3 apply_datatables.py --tenant zera --url https://$DESK_DOMAIN/fineract-provider/api/v1 --user mifos --apply
cd ../../production
```

Then sign in to Desk with tenant `zera` and paste the `fineract` block of `scheme-fragment.json` into
**Scheme settings → Fineract ids**. Product rates are drafts until the Board signs `REVIEW.md`.

Code values the gateway needs (Desk ▸ System ▸ Codes, tenant `zera`): genders "Male"/"Female",
identifier types "National ID"/"Passport", at least one `ClientRejectReason`.

## 5. Gateway service user

```bash
FINERACT_SCRIPT_TENANT=zera ./scripts/create-gateway-user.sh   # after the datatables exist
docker compose up -d gateway
docker compose logs --tail=20 gateway                          # no FineractError from the jobs
```

## 6. Providers (each optional until its channel is switched on)

- `gateway.env` (copy `gateway.env.example`): `FLW_SECRET_KEY`, `FLW_WEBHOOK_HASH` for card. Then
  `PAYMENTS_CHANNELS=card` in `.env` and `docker compose up -d gateway`. In the Flutterwave dashboard
  set the webhook URL to `https://$DESK_DOMAIN/mobile/api/v1/payments/callbacks/card` and the same hash.
- `alerts.env` (copy `../../alerts/.env.example`): SMS / WhatsApp provider keys, `ALERTS_LIVE=true`.
- `SMTP_*` in `.env` for e-mail (OTP by e-mail, reconciliation report, monitor alerts).
- Firebase service account at `./secrets/fcm.json` for push.

## 7. Backups (before any real member data)

```bash
mkdir -p "$BACKUP_DIR"
./scripts/backup.sh && ./scripts/verify-backup.sh
```

Nightly cron for `backup.sh`, an offsite copy (`BACKUP_OFFSITE_CMD`), and the age private key kept
offline. `backup.sh` covers every tenant database in the stack.

## 8. Staff and two-factor

Create named staff users with roles in each tenant (stop using `mifos` day to day), give each an
e-mail address, then `./scripts/enable-2fa.sh` (and `FINERACT_SCRIPT_TENANT=zera ./scripts/enable-2fa.sh`).

## 9. Smoke test

| Check | Expect |
|---|---|
| `https://$DESK_DOMAIN/` | Desk sign-in; tenant `default` and `zera` both sign in |
| `/member/` | member app loads |
| `/mobile/api/v1/health`, `/alerts/api/v1/health` | 200 |
| `/fineract-provider/actuator/health`, `/swagger-ui.html` | 404 |
| Zera flow | register → staff approve → card payment (Flutterwave test keys first) → receipt → reconcile |
| Fee charge | paid joining fee posts to the income account (suspected Fineract 1.16 bug; fallback in `deploy/finance/zera/README.md`) |
