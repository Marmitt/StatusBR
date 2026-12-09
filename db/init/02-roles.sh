#!/bin/sh
# Runs once, when the database is first created. Creates two limited roles so
# the checker and the web app never use the superuser.
set -e
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  -v checker_pw="$CHECKER_PASSWORD" -v web_pw="$WEB_PASSWORD" <<'SQL'
CREATE ROLE checker LOGIN PASSWORD :'checker_pw';
CREATE ROLE web     LOGIN PASSWORD :'web_pw';

-- checker: may only add rows.
GRANT INSERT ON checks TO checker;
GRANT USAGE ON SEQUENCE checks_id_seq TO checker;
-- Only the time column, so a restarted checker knows when it last ran
-- without being able to read results.
GRANT SELECT (checked_at) ON checks TO checker;

-- web: may only read rows.
GRANT SELECT ON checks TO web;
SQL
