#!/usr/bin/env bash
# Prove a backup restores: load it into a throwaway PostgreSQL container and print record counts.
# Does not touch the running stack.   Usage: scripts/verify-backup.sh /var/backups/pivot-sacco/<stamp>
# Encrypted backups need the age private key:  BACKUP_AGE_IDENTITY=/media/usb/backup-key.txt scripts/verify-backup.sh <folder>
set -euo pipefail
# shellcheck source=lib-backup.sh
source "$(dirname "$0")/lib-backup.sh"
src="${1:?backup folder}"
backup_open "$src"
cd "$BACKUP_SRC"

name="pivot-verify-$$"
docker run -d --rm --name "$name" -e POSTGRES_PASSWORD=verify postgres:18.3 > /dev/null
trap 'docker stop "$name" > /dev/null; rm -rf "${BACKUP_TMP:-/nonexistent}"' EXIT
until docker exec "$name" pg_isready -q -U postgres; do sleep 1; done
sleep 2

for f in *.dump; do
  db="${f%.dump}"
  docker exec "$name" createdb -U postgres "$db"
  docker exec -i "$name" pg_restore -U postgres --no-owner -d "$db" < "$f"
done

for f in *.dump; do
tenant_db="${f%.dump}"
[[ "$tenant_db" == fineract_tenants ]] && continue
echo "== $tenant_db"
docker exec "$name" psql -U postgres -d "$tenant_db" -At -F ' ' -c "
  select 'clients',       count(*) from m_client
  union all select 'savings accounts', count(*) from m_savings_account
  union all select 'loans',            count(*) from m_loan
  union all select 'journal entries',  count(*) from acc_gl_journal_entry
  union all select 'users',            count(*) from m_appuser"
done
if [[ -f gateway.sqlite3 ]]; then
  docker run --rm -v "$PWD/gateway.sqlite3:/g.sqlite3:ro" python:3.12-slim python -c "
import sqlite3; c = sqlite3.connect('file:/g.sqlite3?mode=ro', uri=True)
print('gateway integrity', c.execute('pragma integrity_check').fetchone()[0])
for t in ('members', 'audit'):
    print('gateway', t, c.execute(f'select count(*) from {t}').fetchone()[0])"
fi
echo "restore OK: $src"
