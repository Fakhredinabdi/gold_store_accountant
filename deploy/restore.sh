#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."

if [[ $# != 2 ]]; then
    echo "Usage: SHOP_ENV=.env.restore deploy/restore.sh /absolute/backup.tar.age /absolute/identity.txt" >&2
    exit 2
fi
: "${SHOP_ENV:?Set SHOP_ENV to the environment file for a fresh target project}"
archive=$(realpath -- "$1")
identity=$(realpath -- "$2")
umask 077
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
compose=(docker compose --env-file "$SHOP_ENV")
if [[ -n ${SHOP_COMPOSE_OVERRIDE:-} ]]; then
    compose+=(-f compose.yaml -f "$SHOP_COMPOSE_OVERRIDE")
fi

age -d -i "$identity" -o "$work/backup.tar" "$archive"
tar -C "$work" -xf "$work/backup.tar" -- database.dump photos.tar SHA256SUMS
(cd "$work" && sha256sum -c SHA256SUMS)
tar -tf "$work/photos.tar" >/dev/null

if [[ -n $("${compose[@]}" ps --status running -q app) ]]; then
    echo "The target app is running. Restore into a fresh project with only its database started." >&2
    exit 1
fi
"${compose[@]}" up -d --wait db
if [[ $("${compose[@]}" exec -T db sh -ec \
    'psql -XAt --username="$POSTGRES_USER" --dbname="$POSTGRES_DB" -c "SELECT count(*) FROM pg_tables WHERE schemaname = current_schema()"') != 0 ]]; then
    echo "The target database already has tables. Choose a fresh project." >&2
    exit 1
fi
"${compose[@]}" run --no-deps --rm -T app sh -ec '
    if [ -n "$(find /srv/photos -mindepth 1 -print -quit)" ]; then
        echo "The target photo directory already has files. Choose a fresh project." >&2
        exit 1
    fi
    tar -C /srv/photos -xf -
' < "$work/photos.tar"
"${compose[@]}" exec -T db sh -ec \
    'exec pg_restore --exit-on-error --single-transaction --no-owner --no-acl --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"' \
    < "$work/database.dump"
SHOP_ENV="$SHOP_ENV" deploy/migrate.sh
printf '%s\n' "Restore complete. Start the target project with docker compose --env-file $SHOP_ENV up -d --wait."
