#!/usr/bin/env bash
# Restore a backup INTO THE RUNNING PRODUCTION STACK, replacing all current data.
# Run scripts/verify-backup.sh on the folder first.
#   Usage: scripts/restore.sh /var/backups/pivot-sacco/<stamp> --replace-all-data
# Encrypted backups (backup.tar.age) need the age private key from offline storage:
#   BACKUP_AGE_IDENTITY=/media/usb/backup-key.txt scripts/restore.sh <folder> --replace-all-data
set -euo pipefail
src="$(cd "${1:?backup folder}" && pwd)"
[[ "${2:-}" == "--replace-all-data" ]] || { echo "Refusing: pass --replace-all-data to confirm." >&2; exit 1; }
cd "$(dirname "$0")/.."
identity="${BACKUP_AGE_IDENTITY:-}"
set -a; source ./.env; set +a
BACKUP_AGE_IDENTITY="$identity"   # never read the key path from .env: the key does not live here
# shellcheck source=lib-backup.sh
source ./scripts/lib-backup.sh
backup_open "$src"
src="$BACKUP_SRC"
# Every database in the backup: the tenant store first, then each tenant (fineract_default, fineract_zera…).
dbs=(fineract_tenants)
for f in "$src"/*.dump; do
  db="$(basename "$f" .dump)"; [[ "$db" == fineract_tenants ]] || dbs+=("$db")
done
[[ -f "$src/fineract_tenants.dump" && ${#dbs[@]} -ge 2 ]] || { echo "No tenant dumps in $src." >&2; exit 1; }
echo "Restoring databases: ${dbs[*]}"
vol() { docker compose config --format json | python3 -c "import sys,json; print(json.load(sys.stdin)['volumes']['$1']['name'])"; }

docker compose stop caddy monitor gateway alerts fineract
for db in "${dbs[@]}"; do
  docker compose exec -T db dropdb -U "$POSTGRES_SUPERUSER" --if-exists "$db" < /dev/null
  docker compose exec -T db createdb -U "$POSTGRES_SUPERUSER" -O "$FINERACT_DB_USER" "$db" < /dev/null
  docker compose exec -T db pg_restore -U "$POSTGRES_SUPERUSER" --no-owner --role="$FINERACT_DB_USER" -d "$db" < "$src/$db.dump"
done

docker run --rm -i -v "$(vol content):/data" busybox:1.37 sh -c 'rm -rf /data/* && tar -C /data -xzf - && chown -R 1000:1000 /data' < "$src/content.tar.gz"

# Member gateway database (members, payments, content, support, audit). Old WAL files are removed
# so SQLite cannot replay them over the restored copy.
if [[ -f "$src/gateway.sqlite3" ]]; then
  docker run --rm -i -v "$(vol gateway_data):/data" busybox:1.37 sh -c \
    'rm -f /data/gateway.sqlite3-wal /data/gateway.sqlite3-shm && cat > /data/gateway.sqlite3 && chown 1000:1000 /data/gateway.sqlite3 && chmod 600 /data/gateway.sqlite3' \
    < "$src/gateway.sqlite3"
  echo "gateway database restored"
fi
if [[ -f "$src/alerts-data.tar.gz" ]]; then
  docker run --rm -i -v "$(vol alerts_data):/data" busybox:1.37 sh -c 'rm -rf /data/* && tar -C /data -xzf - && chown -R 1000:1000 /data' < "$src/alerts-data.tar.gz"
  echo "alerts data restored"
fi

docker compose up -d
echo "Restored from $src. Wait for Fineract to report healthy: docker compose ps"
