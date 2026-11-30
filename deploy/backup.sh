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

# Originals use unique names and remain available after a photo is replaced.
"${compose[@]}" exec -T db sh -ec \
    'exec pg_dump --format=custom --no-owner --no-acl --username="$POSTGRES_USER" "$POSTGRES_DB"' \
    > "$work/database.dump"
"${compose[@]}" exec -T app tar -C /srv/photos -cf - . > "$work/photos.tar"
(
    cd "$work"
    sha256sum database.dump photos.tar > SHA256SUMS
    tar -cf - database.dump photos.tar SHA256SUMS
) | age -r "$BACKUP_RECIPIENT" -o "$partial"
destination_file="$destination/ganjineh-$stamp.tar.age"
mv -T -- "$partial" "$destination_file"
printf '%s\n' "$destination_file"
