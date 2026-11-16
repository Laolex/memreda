#!/bin/sh
# Runs once, when the data volume is first initialized.
# Creates two non-superuser roles and the dev and test databases:
#   migrator: owns the databases and runs migrations (DDL).
#   app:      runtime role; CONNECT only. Schema and table privileges are
#             granted by migrations.
# Values are passed as psql variables, so they are quoted by psql (:'var', :"var").
set -eu

: "${MEMREDA_DB_NAME:?}" "${MEMREDA_DB_APP_USER:?}" "${MEMREDA_DB_APP_PASSWORD:?}"
: "${MEMREDA_DB_MIGRATOR_USER:?}" "${MEMREDA_DB_MIGRATOR_PASSWORD:?}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  --set=db="$MEMREDA_DB_NAME" \
  --set=test_db="${MEMREDA_DB_NAME}_test" \
  --set=app_user="$MEMREDA_DB_APP_USER" \
  --set=app_pw="$MEMREDA_DB_APP_PASSWORD" \
  --set=mig_user="$MEMREDA_DB_MIGRATOR_USER" \
  --set=mig_pw="$MEMREDA_DB_MIGRATOR_PASSWORD" <<'SQL'
CREATE ROLE :"mig_user" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD :'mig_pw';
CREATE ROLE :"app_user" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT PASSWORD :'app_pw';

CREATE DATABASE :"db" OWNER :"mig_user";
CREATE DATABASE :"test_db" OWNER :"mig_user";

REVOKE ALL ON DATABASE :"db" FROM PUBLIC;
REVOKE ALL ON DATABASE :"test_db" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db" TO :"app_user";
GRANT CONNECT ON DATABASE :"test_db" TO :"app_user";
SQL
