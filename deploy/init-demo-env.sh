#!/bin/sh
# Create deploy/.env.demo with fresh random secrets (never overwrites). Run on the server.
# Prints the judge password once; store it in the Devpost submission's credentials field.
set -eu
cd "$(dirname "$0")"
if [ -e .env.demo ]; then
  echo "deploy/.env.demo exists; not overwriting" >&2
  exit 1
fi
rand() { python3 -c "import secrets; print(secrets.token_urlsafe($1))"; }
# memreda.seed.DEMO_TENANT_ID: the deterministic id of the labelled demonstration tenant
# (tests/unit/test_deploy_demo.py keeps this in step with the code).
tenant=ccaf2f51-2d20-5b86-962f-e5ff068e7482
umask 077
password=$(rand 18)
cat > .env.demo <<EOF
POSTGRES_PASSWORD=$(rand 32)
MEMREDA_DB_NAME=memreda
MEMREDA_DB_APP_USER=memreda_app
MEMREDA_DB_APP_PASSWORD=$(rand 32)
MEMREDA_DB_MIGRATOR_USER=memreda_migrator
MEMREDA_DB_MIGRATOR_PASSWORD=$(rand 32)
MEMREDA_DEMO_ACCESS_PASSWORD=$password
MEMREDA_DEMO_ACCESS_SECRET=$(rand 48)
MEMREDA_DEMO_TENANT_ID=$tenant
EOF
echo "wrote deploy/.env.demo (mode 600)"
echo "judge password: $password"
