#!/bin/bash
set -euo pipefail
export PG_APP_PASSWORD="$(cat "$APP_PASSWORD_FILE")"
psql -v ON_ERROR_STOP=1 --username postgres --dbname polygraph <<'SQL'
\getenv app_password PG_APP_PASSWORD
CREATE ROLE polygraph LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD :'app_password';
ALTER DATABASE polygraph OWNER TO polygraph;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE,CREATE ON SCHEMA public TO polygraph;
SQL
unset PG_APP_PASSWORD
