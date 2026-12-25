#!/bin/sh
# Runs once, when the database volume is empty. n8n and the lead desk get their own database and account.
set -eu
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -v n8n_pw="$N8N_DB_PASSWORD" -v app_pw="$APP_DB_PASSWORD" <<'SQL'
create role n8n login password :'n8n_pw';
create database n8n owner n8n;
create role leaddesk login password :'app_pw';
create database leaddesk owner leaddesk;
revoke connect on database n8n from public;
revoke connect on database leaddesk from public;
SQL
