#!/usr/bin/env bash
# Nightly backup: every Fineract database (tenant store + each tenant) (pg_dump custom format), role definitions, the member
# gateway database (members, payments, content, support enquiries and attachments, audit), alerts
# data and the client photo/document volume. Schedule it (cron / launchd / systemd timer), e.g.:
#   30 1 * * *  /opt/pivot-sacco/deploy/production/scripts/backup.sh >> /var/log/pivot-backup.log 2>&1
#
# Encryption: the backup is encrypted with age (https://age-encryption.org) to the PUBLIC key(s) in
# BACKUP_AGE_RECIPIENT (comma-separated). The private key is kept OFF this server (two offline copies,
# see docs/zera/operations.md) and is only needed to restore. Output:
#   $BACKUP_DIR/<stamp>/backup.tar.age   encrypted tar of the files below (contains its own SHA256SUMS)
#   $BACKUP_DIR/<stamp>/SHA256SUMS       checksum of the ciphertext (verifiable without the key)
# Without a recipient it refuses to run, unless BACKUP_ALLOW_PLAINTEXT=true (old layout: plain files).
# age comes from the host if installed (apt install age), else from a throwaway alpine:3.20 container.
set -euo pipefail
sha256() { if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }
cd "$(dirname "$0")/.."
set -a; source ./.env; set +a

: "${BACKUP_DIR:?}" "${BACKUP_RETENTION_DAYS:=30}"
recipients="${BACKUP_AGE_RECIPIENT:-}"
if [[ -z "$recipients" && "${BACKUP_ALLOW_PLAINTEXT:-false}" != true ]]; then
  echo "Refusing to write an unencrypted backup: set BACKUP_AGE_RECIPIENT (age public key) in .env," >&2
  echo "or BACKUP_ALLOW_PLAINTEXT=true for a test install." >&2
  exit 1
fi
age_encrypt() { # stdin -> stdout, to every recipient
  local args=() r
  IFS=',' read -ra rs <<< "$recipients"
  for r in "${rs[@]}"; do r="${r// /}"; [[ -n "$r" ]] && args+=(-r "$r"); done
  if command -v age > /dev/null; then
    age "${args[@]}"
  else
    docker run --rm -i alpine:3.20 sh -c 'apk add -q --no-cache age > /dev/null && exec age "$@"' _ "${args[@]}"
  fi
}
tenant_db="${FINERACT_TENANT_DB_NAME:-fineract_default}"
stamp="$(TZ=Africa/Kampala date +%Y%m%d-%H%M%S)"
umask 077
if [[ -n "$recipients" ]]; then
  # Plain files are staged in a hidden folder (same encrypted disk), then removed.
  staging="$BACKUP_DIR/.staging-$stamp"
  trap 'rm -rf "$staging"' EXIT
  dest="$staging"
else
  dest="$BACKUP_DIR/$stamp"
fi
mkdir -p "$dest"

dc() { docker compose "$@"; }

echo "[$stamp] backing up to $dest"
# Every tenant database in the tenant store (a second scheme added with add-tenant.sh included).
tenant_dbs="$(dc exec -T db psql -U "$POSTGRES_SUPERUSER" -d fineract_tenants -At \
  -c "select distinct schema_name from tenant_server_connections order by 1" < /dev/null)"
[[ -n "$tenant_dbs" ]] || tenant_dbs="$tenant_db"
dbs=(fineract_tenants $tenant_dbs)
echo "[$stamp] databases: ${dbs[*]}"
for db in "${dbs[@]}"; do
  dc exec -T db pg_dump -U "$POSTGRES_SUPERUSER" -Fc --no-owner "$db" < /dev/null > "$dest/$db.dump"
done
dc exec -T db pg_dumpall -U "$POSTGRES_SUPERUSER" --roles-only < /dev/null > "$dest/roles.sql"

content_vol="$(dc config --format json | python3 -c 'import sys,json; print(json.load(sys.stdin)["volumes"]["content"]["name"])')"
docker run --rm -v "$content_vol:/data:ro" busybox:1.37 tar -C /data -czf - . > "$dest/content.tar.gz"

# Member gateway: PIN hashes, device bindings, limits and the mobile audit trail (online SQLite backup).
dc exec -T gateway python -c "import sqlite3; s=sqlite3.connect('/data/gateway.sqlite3'); d=sqlite3.connect('/data/backup.sqlite3'); s.backup(d); d.close()" < /dev/null
dc cp gateway:/data/backup.sqlite3 "$dest/gateway.sqlite3"
dc exec -T gateway python -c "import os; os.remove('/data/backup.sqlite3')" < /dev/null

# Alerts: delivery log, idempotency keys and send caps. Optional — skipped if the service isn't running.
if ! dc exec -T alerts tar -C /app/data -czf - . < /dev/null > "$dest/alerts-data.tar.gz" 2> /dev/null; then
  rm -f "$dest/alerts-data.tar.gz"
  echo "alerts data not backed up (service not running)" >&2
fi

# A dump that pg_restore cannot list is not a backup.
for db in "${dbs[@]}"; do
  dc exec -T db pg_restore --list < "$dest/$db.dump" > /dev/null
done
(cd "$dest" && sha256 ./* > SHA256SUMS)

if [[ -n "$recipients" ]]; then
  final="$BACKUP_DIR/$stamp"
  mkdir -p "$final"
  tar -C "$dest" -cf - . | age_encrypt > "$final/backup.tar.age.part"
  mv "$final/backup.tar.age.part" "$final/backup.tar.age"
  (cd "$final" && sha256 backup.tar.age > SHA256SUMS)
  rm -rf "$staging"
  dest="$final"
  echo "[$stamp] encrypted for: $recipients"
fi
echo "[$stamp] ok: $(du -sh "$dest" | cut -f1)"

if [[ -n "${BACKUP_OFFSITE_CMD:-}" ]]; then
  bash -c "$BACKUP_OFFSITE_CMD" _ "$dest"
  echo "[$stamp] off-site copy done"
fi

# Retention: remove backup folders older than BACKUP_RETENTION_DAYS (only our timestamped folders).
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20[0-9][0-9][01][0-9][0-3][0-9]-*' \
  -mtime +"$BACKUP_RETENTION_DAYS" -print -exec rm -rf {} +
