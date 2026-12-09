#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."

: "${BACKUP_RECIPIENT:?Set BACKUP_RECIPIENT to the age public recipient}"
if [[ -n ${BACKUP_MOUNT:-} ]]; then
    mountpoint -q -- "$BACKUP_MOUNT"
fi
umask 077
destination="${BACKUP_DIRECTORY:-${BACKUP_MOUNT:?Set BACKUP_MOUNT or BACKUP_DIRECTORY}/ganjineh}"
mkdir -p -- "$destination"
work=$(mktemp -d)
partial=$(mktemp "$destination/.backup.XXXXXXXX")
trap 'rm -rf -- "$work"; rm -f -- "$partial"' EXIT
compose=(docker compose --env-file "${SHOP_ENV:-.env}")
if [[ -n ${SHOP_COMPOSE_OVERRIDE:-} ]]; then
    compose+=(-f compose.yaml -f "$SHOP_COMPOSE_OVERRIDE")
fi
stamp=$(date -u +%Y%m%dT%H%M%SZ)

if [[ ${BACKUP_POINT_IN_TIME:-0} == 1 ]]; then
    database=cluster.tar
    prefix=pitr
    # Create and verify a physical base backup. PostgreSQL streams the WAL required by the base.
    "${compose[@]}" exec -T db sh -ec '
        mode=$(psql -XAt --username="$POSTGRES_USER" --dbname="$POSTGRES_DB" -c "SHOW archive_mode")
        if [ "$mode" != on ]; then
            echo "Enable and verify WAL archiving before taking a base backup." >&2
            exit 1
        fi
        snapshot=$(mktemp -d)
        trap '\''rm -rf -- "$snapshot"'\'' EXIT
        pg_basebackup --pgdata="$snapshot" --wal-method=stream --checkpoint=fast --username="$POSTGRES_USER"
        pg_verifybackup "$snapshot" >&2
        tar -C "$snapshot" -cf - .
    ' > "$work/$database"
else
    database=database.dump
    prefix=ganjineh
    "${compose[@]}" exec -T db sh -ec \
        'exec pg_dump --format=custom --no-owner --no-acl --username="$POSTGRES_USER" "$POSTGRES_DB"' \
        > "$work/$database"
fi
# Originals use unique names and remain available after a photo is replaced.
"${compose[@]}" exec -T app tar -C /srv/photos -cf - . > "$work/photos.tar"
(
    cd "$work"
    sha256sum "$database" photos.tar > SHA256SUMS
    tar -cf - "$database" photos.tar SHA256SUMS
) | age -r "$BACKUP_RECIPIENT" -o "$partial"
destination_file="$destination/$prefix-$stamp.tar.age"
mv -T -- "$partial" "$destination_file"
printf '%s\n' "$destination_file"
