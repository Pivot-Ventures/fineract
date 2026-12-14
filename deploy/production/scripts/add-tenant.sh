#!/usr/bin/env bash
# Add a second Fineract tenant (e.g. the Zera Covenant Scheme) to this stack. Fineract has no API for
# this: the tenant is registered in the tenant store and Fineract builds its schema on the next start.
#
#   ./scripts/add-tenant.sh zera "Zera Covenant Scheme"
#
# - creates database fineract_<id> owned by the Fineract role (no other access)
# - copies the default tenant's connection row with only the database name changed, inside Postgres,
#   so no password is typed or shown
# - adds the tenant (timezone Africa/Kampala) and restarts Fineract, then waits until it is healthy
# Safe to re-run: existing pieces are left as they are.
# Afterwards: FINERACT_SCRIPT_TENANT=<id> ./scripts/harden-tenant.sh  (the new tenant starts with
# Fineract's default mifos / password admin), then the tenant's finance and datatable scripts.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source ./.env; set +a

id="${1:-}"; name="${2:-}"
if [[ ! "$id" =~ ^[a-z][a-z0-9]{1,30}$ || -z "$name" ]]; then
  echo "usage: $0 <tenant-id: lowercase letters/digits> <display name>" >&2; exit 2
fi
db="fineract_${id}"
default_db="${FINERACT_TENANT_DB_NAME:-fineract_default}"
tz="Africa/Kampala"

psql() { docker compose exec -T db psql -v ON_ERROR_STOP=1 -U "$POSTGRES_SUPERUSER" "$@"; }

if [[ "$(psql -d postgres -tAc "select 1 from pg_database where datname='$db'" < /dev/null)" == 1 ]]; then
  echo "• database $db already exists"
else
  psql -d postgres -c "CREATE DATABASE $db OWNER ${FINERACT_DB_USER}" -c "REVOKE ALL ON DATABASE $db FROM PUBLIC" < /dev/null > /dev/null
  echo "✓ database $db created (owner ${FINERACT_DB_USER})"
fi

# Name is passed as a psql variable (:'name'), so quotes in it cannot break the SQL.
psql -d fineract_tenants -q -v id="$id" -v db="$db" -v name="$name" -v tz="$tz" -v src="$default_db" <<'SQL'
BEGIN;
INSERT INTO tenant_server_connections (schema_server, schema_name, schema_server_port, schema_username, schema_password,
  auto_update, pool_initial_size, pool_validation_interval, pool_remove_abandoned, pool_remove_abandoned_timeout,
  pool_log_abandoned, pool_abandon_when_percentage_full, pool_test_on_borrow, pool_max_active, pool_min_idle, pool_max_idle,
  pool_suspect_timeout, pool_time_between_eviction_runs_millis, pool_min_evictable_idle_time_millis,
  schema_connection_parameters, master_password_hash)
SELECT schema_server, :'db', schema_server_port, schema_username, schema_password,
  auto_update, pool_initial_size, pool_validation_interval, pool_remove_abandoned, pool_remove_abandoned_timeout,
  pool_log_abandoned, pool_abandon_when_percentage_full, pool_test_on_borrow, pool_max_active, pool_min_idle, pool_max_idle,
  pool_suspect_timeout, pool_time_between_eviction_runs_millis, pool_min_evictable_idle_time_millis,
  schema_connection_parameters, master_password_hash
FROM tenant_server_connections
WHERE schema_name = :'src'
  AND NOT EXISTS (SELECT 1 FROM tenant_server_connections WHERE schema_name = :'db');
INSERT INTO tenants (identifier, name, timezone_id, joined_date, created_date, oltp_id, report_id)
SELECT :'id', :'name', :'tz', CURRENT_DATE, now(), c.id, c.id
FROM tenant_server_connections c
WHERE c.schema_name = :'db' AND NOT EXISTS (SELECT 1 FROM tenants WHERE identifier = :'id');
COMMIT;
SQL
row="$(psql -d fineract_tenants -tAc "select t.identifier||' → '||c.schema_name||' ('||t.timezone_id||')' from tenants t join tenant_server_connections c on c.id=t.oltp_id where t.identifier='$id'" < /dev/null)"
[[ -n "$row" ]] || { echo "Tenant '$id' was not registered (is $default_db the default tenant's database?)." >&2; exit 1; }
echo "✓ tenant $row"

echo "Restarting Fineract so it builds the new tenant's schema (a few minutes)…"
docker compose restart fineract > /dev/null
for _ in $(seq 1 60); do
  [[ "$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q fineract)")" == healthy ]] && break
  sleep 10
done
tables="$(psql -d "$db" -tAc "select count(*) from information_schema.tables where table_schema='public'" < /dev/null)"
if (( tables < 100 )); then
  echo "Fineract is up but $db has only $tables tables; check 'docker compose logs fineract'." >&2; exit 1
fi
echo "✓ $db has $tables tables"
echo "Next: FINERACT_SCRIPT_TENANT=$id ./scripts/harden-tenant.sh"
