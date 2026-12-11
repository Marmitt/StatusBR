#!/bin/sh
# Applies every file in migrations/, in name order. Each file must be safe to
# run again (IF NOT EXISTS and similar), and runs as one transaction (-1): if
# any statement fails, nothing in that file is applied. (So no statement that
# cannot run in a transaction, such as CREATE INDEX CONCURRENTLY.)
#
# Runs in two places with the same files:
#  - once, when a new database is created (after the schema and the roles),
#    so a new database, a rebuilt server or a restore drill gets the latest
#    schema;
#  - on every deploy, from the one-shot "migrate" service in
#    docker-compose.yml, so the running database gets new changes before the
#    new checker and web app start.
set -eu
dir=/docker-entrypoint-initdb.d/migrations
if [ ! -d "$dir" ]; then
  echo "migrations: $dir is missing; mount db/init there" >&2
  exit 1
fi
for f in "$dir"/*.sql; do
  [ -e "$f" ] || continue
  echo "migrations: applying $(basename "$f")"
  psql -v ON_ERROR_STOP=1 -1 -q -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f "$f"
done
echo "migrations: done"
