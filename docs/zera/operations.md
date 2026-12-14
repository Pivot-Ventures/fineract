# Zera Covenant Scheme platform — operations and disaster-recovery runbook

Scope §7: hosting with backup and disaster recovery, encryption in transit and at rest, MFA for
administrators, system monitoring, tested business continuity. Everything here runs from
`deploy/production/` (see its README for first install). Commands assume
`cd /opt/pivot-sacco/deploy/production`.

## 1. What runs and where the data lives

| Service | Holds | Volume / path | In nightly backup |
|---|---|---|---|
| `db` (PostgreSQL 18) | Fineract: members, accounts, GL, users, roles, maker-checker command log (`m_portfolio_command_source`) | `pgdata` | `fineract_tenants.dump`, `<tenant>.dump`, `roles.sql` |
| `fineract` | client photos and documents | `content` | `content.tar.gz` |
| `gateway` | member PINs (hashed), devices, sessions, payment intents, announcements + attachments, read receipts, push tokens, notification preferences, savings goals, support enquiries + attachments, statement register, gateway audit trail | `gateway_data` (`gateway.sqlite3`) | `gateway.sqlite3` (online SQLite backup) |
| `alerts` | SMS/WhatsApp delivery log, templates, send caps | `alerts_data` | `alerts-data.tar.gz` |
| `caddy` | TLS certificates and keys | `caddy_data` | no — re-issued automatically (internal CA: staff PCs must re-trust the new root) |
| `monitor` | last check state | `monitor_state` | no |
| host | `.env`, `alerts.env`, `secrets/` | repository folder | **no — keep them in the password manager** |

## 2. Recovery objectives

| | Target | How |
|---|---|---|
| **RPO** (data that may be lost) | **24 h** | nightly `scripts/backup.sh` at 01:30 Kampala + off-site copy (`BACKUP_OFFSITE_CMD`) |
| **RTO** (time to service) | **4 h** | new server from this repository + latest off-site backup + offline age key (§5) |

Upgrade path to RPO ≈ 15 min: continuous WAL archiving with pgBackRest (or `archive_command` to object
storage) for the `db` service, plus an hourly gateway SQLite backup. Recommended once member
volumes justify it; payments are reconcilable from provider statements in the meantime (§3.8 of the scope).

## 3. Encryption

**In transit.** Caddy terminates TLS (Let's Encrypt, or its internal CA on a LAN) with HSTS; everything
behind it is on the private `backend` Docker network. Fineract, the gateway and alerts publish no ports.

**At rest — disks.** PostgreSQL has no transparent data encryption, so the whole Docker data directory
and the local backup folder go on a LUKS2-encrypted disk: `scripts/setup-luks.sh --device /dev/sdX`
(dry run prints every step; `--i-understand-this-erases` executes). Choose:
- key file on the root disk (unattended reboots; protects lost/decommissioned data disks and volume snapshots), or
- `--passphrase-only` (also protects a stolen server; someone types the passphrase after each reboot).
Store the LUKS header backup and passphrase in the password manager. Cloud hosts: additionally enable
the provider's volume encryption.

**At rest — backups.** `backup.sh` encrypts each backup with [age](https://age-encryption.org) to the
public key(s) in `BACKUP_AGE_RECIPIENT` and refuses to write plaintext unless `BACKUP_ALLOW_PLAINTEXT=true`.
Key custody:
1. Generate the key pair on an offline machine: `age-keygen -o zera-backup-key.txt` (prints the public key).
2. Put only the **public** key (`age1…`) in `.env` as `BACKUP_AGE_RECIPIENT`. Two keys (comma-separated) let
   either of two custodians restore.
3. Keep the **private** key in two offline places (e.g. sealed USB in the SACCO safe + the chair's password
   manager). **Never** on the server or next to the off-site copies. Losing every copy makes all backups unreadable.

## 4. Backups

- Schedule: `30 1 * * * /opt/pivot-sacco/deploy/production/scripts/backup.sh >> /var/log/pivot-backup.log 2>&1`
- Output: `$BACKUP_DIR/<stamp>/backup.tar.age` + `SHA256SUMS` (of the ciphertext). Inside the archive: both
  database dumps (checked with `pg_restore --list` before encryption), `roles.sql`, `content.tar.gz`,
  `gateway.sqlite3`, `alerts-data.tar.gz` and their own `SHA256SUMS`.
- Off-site: `BACKUP_OFFSITE_CMD` (e.g. `rclone copy "$1" offsite:zera-backups/$(basename "$1")`). Only ciphertext leaves the server.
- Retention: `BACKUP_RETENTION_DAYS` (default 30) locally; off-site keep 30 daily + 12 monthly.
- The monitor alerts when the newest backup is older than 26 h or incomplete.

## 5. Restore

### 5a. Restore drill (quarterly — proves backups work; touches nothing in production)
1. Copy the newest **off-site** backup folder to a workstation or scratch server with Docker.
2. Fetch the age private key from offline storage onto that machine (not the production server).
3. `BACKUP_AGE_IDENTITY=/path/zera-backup-key.txt deploy/production/scripts/verify-backup.sh <folder>`
   It checks checksums, decrypts into a private temp folder (wiped on exit), restores both databases into a
   throwaway PostgreSQL and prints record counts plus the gateway database integrity and counts.
4. Compare counts with Desk (members, savings accounts, journal entries) for the backup date.
5. Remove the key from the machine. Record the drill:

```
Date / by:            Backup stamp:            Source (off-site location):
Checksums OK:  Y/N    Decrypt OK:  Y/N         pg_restore OK:  Y/N     Gateway integrity: ok/…
Counts (clients / savings / loans / journal entries / users / gateway members):
Time taken:           Issues / follow-ups:
```

### 5b. Restore into production (data loss or corruption)
1. Announce downtime. Stop new payments at the providers if the outage is long.
2. `BACKUP_AGE_IDENTITY=/media/usb/zera-backup-key.txt ./scripts/restore.sh $BACKUP_DIR/<stamp> --replace-all-data`
   (stops caddy, monitor, gateway, alerts, fineract; restores both databases, documents, the gateway
   database and alerts data; starts everything).
3. `docker compose ps` until healthy; sign in to Desk; check the latest members and journal entries.
4. Reconcile payments received after the backup time from provider/bank statements (Reconciliation page);
   the UNIQUE provider reference prevents double posting.
5. Remove the key file from the server.

### 5c. Total loss of the server (RTO 4 h)
1. New Linux server (4 vCPU / 8 GB / 100 GB), Docker; `setup-luks.sh` on its data disk.
2. Clone the repository at the deployed tag; restore `.env`, `alerts.env`, `secrets/` from the password manager.
3. `docker compose up -d db` then follow 5b with the latest off-site backup.
4. Point DNS at the new server (Let's Encrypt re-issues). With `CADDY_TLS=internal`, re-distribute the new root certificate.
5. Re-run `scripts/create-gateway-user.sh` only if the gateway password in `.env` was lost.

## 6. Monitoring

The `monitor` service (stdlib Python, `deploy/production/monitor/`) runs every `MONITOR_INTERVAL` (300 s):

| Check | Problem when |
|---|---|
| `fineract` | actuator health is not `UP` |
| `gateway`, `alerts` | `/v1/health` not 200 |
| `gateway_errors` | 5xx rate in the gateway's last 5 min > `MONITOR_ERROR_RATE` (5 %) with ≥ 20 requests (`/v1/ops/metrics`, `X-Monitor-Key`) |
| `caddy_tls` | TLS handshake fails or the certificate expires in < 14 days |
| `disk_root`, `disk_backups` | < 15 % free |
| `backup_fresh` | newest backup > 26 h old or missing `SHA256SUMS` |

Alerts are sent on state change (problem / recovered) and as a reminder every 6 h while failing:
e-mail to `MONITOR_EMAIL_TO` (gateway `SMTP_*` settings) and SMS to `MONITOR_SMS_TO` through the alerts
service (event type `ops_alert`; until the alerts service adds that type the SMS is logged as skipped).
- See current state: `docker compose run --rm monitor python /srv/monitor.py --once`
- Silence during planned work: `docker compose stop monitor` (start it again afterwards; recovery is announced).
- Gateway errors: structured JSON logs (`LOG_FORMAT=json`), optional `SENTRY_DSN`.

Logs: `docker compose logs <service>` (json-file, 5 × 50 MB per service). Caddy access logs are JSON on stdout.
Phone numbers and IDs are masked in gateway and alerts logs. Security-relevant events: Fineract command
log (Desk → Audit trail), gateway audit table (same page), failed logins (Fineract lockout after 5).

## 7. Incident response (outline)
1. Detect (monitor alert, staff report). Open an incident note with times.
2. Contain: stop the affected service; for suspected credential compromise disable the Fineract user,
   rotate the secret (§9), invalidate sessions (restart the gateway for member sessions).
3. If personal data may be affected, follow the breach procedure in `data-protection.md` (notification clock starts).
4. Recover (§5), verify, close with a short post-incident review.

## 8. Administrator MFA (Fineract two-factor)

- Fineract runs with `FINERACT_SECURITY_2FA_ENABLED` (`FINERACT_2FA_ENABLED` in `.env`). Desk asks for the
  e-mailed 6-digit code after the password and sends `Fineract-Platform-TFA-Token` on every call; the token
  lasts 12 h (the Desk absolute session) and is invalidated at logout.
- Turn on: give every staff user an e-mail address (Desk → Users), run `create-gateway-user.sh` (grants the
  gateway `BYPASS_TWOFACTOR`), set `FINERACT_SMTP_*`, then `scripts/enable-2fa.sh`.
- **Exemptions:** only machine users that cannot receive codes. Today that is the gateway service user
  (`mobile-gateway`, role "Mobile Gateway", permission `BYPASS_TWOFACTOR`). The alerts service has no Fineract
  user of its own: it reads Fineract with the Desk user's credentials (so it must forward the user's 2FA
  token). Never grant `BYPASS_TWOFACTOR` to a role a person holds; review quarterly:
  Desk → Roles → each role → `BYPASS_TWOFACTOR` must be unticked everywhere except "Mobile Gateway".
- Lost mailbox / no code: another administrator corrects the user's e-mail in Desk → Users. Break-glass
  (no administrator can sign in): on the server set `FINERACT_2FA_ENABLED=false`, `docker compose up -d fineract`,
  fix the user, set it back to `true` and restart. Record every break-glass use in the incident log.
- **Expired passwords deadlock (Fineract limitation):** with 2FA on, a user whose password has expired, or who
  must change it on first sign-in, cannot finish: `GET /twofactor` refuses users who must renew, and
  `POST /users/{id}/pwd` demands a 2FA token. Desk explains this and tells the user to ask an administrator,
  who sets a new password for them in Desk → Users. To avoid it, after enabling 2FA either turn off
  `force-password-reset-on-first-login` (create users with a password the administrator hands over and asks
  them to change from Desk while signed in) or keep it and expect an administrator reset for every new user;
  keep `force-password-reset-days` only if administrators can handle the resets it causes.
- The gateway still checks Desk staff with the password only (`app/fineract.py` `staff_permissions`); Desk already
  sends `X-Staff-TFA-Token`. Until the gateway verifies it against Fineract, gateway staff routes rely on the
  password plus the Fineract permission check — see the open issue in the WS-G report.
- Scripts that call Fineract (`create-gateway-user.sh`, `enable-2fa.sh`) prompt for the code themselves
  (`scripts/lib-fineract.sh`). Run `harden-tenant.sh` before enabling 2FA (the built-in `mifos` user has no e-mail).

## 9. Keys and rotation

| Secret | Where | Rotate | Effect |
|---|---|---|---|
| Database / tenant master passwords | `.env` | only with a planned migration | — |
| `GATEWAY_FINERACT_PASSWORD` | `.env` | yearly: `create-gateway-user.sh` | gateway restarts |
| `ALERTS_SERVICE_KEY` | `.env` | yearly: edit, `docker compose up -d gateway alerts monitor` | — |
| `MEMBER_CARD_KEY` | `.env` | only if leaked | **every issued member-card QR stops verifying**; members re-open the card in the app |
| `MONITOR_KEY` | `.env` | any time: edit, `docker compose up -d gateway monitor` | — |
| Backup age key | offline | if a custodian leaves: new key, update `BACKUP_AGE_RECIPIENT` | old backups still need the old key — keep it until they expire |
| FCM service account | `secrets/fcm.json` | yearly in Firebase console | — |

## 10. Certificates
Let's Encrypt renews automatically (Caddy). With `CADDY_TLS=internal` the root is valid ~10 years and leaf
certificates renew automatically; the monitor warns 14 days before any expiry.

## 11. Upgrades
Follow `deploy/production/README.md` §5: backup → test on a staging copy restored from that backup →
pin the image digest → `docker compose up -d`. After upgrading, run `gen-secrets.sh` (adds new settings such as
`MEMBER_CARD_KEY`, `MONITOR_KEY`) and `docker compose up -d --build gateway monitor`.
