#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
compose=(docker compose --env-file "${SHOP_ENV:-.env}")
if [[ -n ${SHOP_COMPOSE_OVERRIDE:-} ]]; then
    compose+=(-f compose.yaml -f "$SHOP_COMPOSE_OVERRIDE")
fi
roles() {
    "${compose[@]}" exec -T db sh -ec '
        : "${POSTGRES_MIGRATION_PASSWORD:?}" "${POSTGRES_WEB_PASSWORD:?}"
        exec psql -X -v ON_ERROR_STOP=1 --single-transaction --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"
    ' < deploy/roles.sql
}
"${compose[@]}" up -d --wait db
roles
"${compose[@]}" run --no-deps --rm -T migrate python manage.py migrate --noinput
roles
if [[ -n ${ACCOUNTING_OWNER:-} ]]; then
    "${compose[@]}" run --no-deps --rm -T migrate python manage.py accounting_owner "$ACCOUNTING_OWNER"
fi
