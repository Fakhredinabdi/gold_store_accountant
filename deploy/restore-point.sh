#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."

if [[ $# != 4 ]]; then
    echo "Usage: SHOP_ENV=.env.restore PITR_WAL_DIRECTORY=/archive deploy/restore-point.sh new-project base.tar.age identity.txt 2026-12-09T14:30:00+03:30" >&2
    exit 2
fi
: "${SHOP_ENV:?Set SHOP_ENV to the environment for the isolated recovery project}"
: "${PITR_WAL_DIRECTORY:?Set PITR_WAL_DIRECTORY to the source WAL archive}"
project=$1
archive=$(realpath -- "$2")
identity=$(realpath -- "$3")
target=$4
if [[ ! $project =~ ^[a-z0-9][a-z0-9_-]*$ || ! $target =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})$ ]]; then
    echo "Use a fresh Compose project name and an ISO time with a UTC offset." >&2
    exit 2
fi
postgres_target=$(date -u --date="$target" '+%Y-%m-%d %H:%M:%S.%6N+00')

compose=(docker compose --env-file "$SHOP_ENV" --project-name "$project" -f compose.yaml -f deploy/compose.pitr-restore.yaml)
if [[ -n $(docker ps -aq --filter "label=com.docker.compose.project=$project") ]] ||
    [[ -n $(docker volume ls -q --filter "label=com.docker.compose.project=$project") ]]; then
    echo "The recovery project already exists. Choose a fresh name." >&2
    exit 1
fi

umask 077
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
age -d -i "$identity" "$archive" | tar -C "$work" -xf - -- cluster.tar photos.tar SHA256SUMS
(cd "$work" && sha256sum -c SHA256SUMS)
photo_archive="$work/photos.tar"
if [[ -n ${PITR_PHOTO_BACKUP:-} ]]; then
    mkdir "$work/later-photos"
    age -d -i "$identity" "$PITR_PHOTO_BACKUP" | tar -C "$work/later-photos" -xf - -- photos.tar SHA256SUMS
    (cd "$work/later-photos" && sha256sum --ignore-missing -c SHA256SUMS)
    photo_archive="$work/later-photos/photos.tar"
fi
tar -tf "$photo_archive" >/dev/null

"${compose[@]}" run --rm --no-deps -T --user root --entrypoint sh db -ec '
    if [ -n "$(find "$PGDATA" -mindepth 1 -print -quit)" ]; then
        echo "Recovery database directory is not empty." >&2
        exit 1
    fi
    tar -C "$PGDATA" -xf -
    cat >> "$PGDATA/postgresql.auto.conf" <<EOF
restore_command = '\''cp /wal-archive/%f %p'\''
recovery_target_time = '\''$1'\''
recovery_target_timeline = '\''current'\''
recovery_target_action = '\''promote'\''
EOF
    touch "$PGDATA/recovery.signal"
    chown -R postgres:postgres "$PGDATA"
    chmod 700 "$PGDATA"
' sh "$postgres_target" < "$work/cluster.tar"

"${compose[@]}" up -d db
for ((attempt = 0; attempt < 60; attempt++)); do
    if [[ $("${compose[@]}" exec -T db sh -ec +        'psql -XAt --username="$POSTGRES_USER" --dbname="$POSTGRES_DB" -c "SELECT pg_is_in_recovery()"' 2>/dev/null) == f ]]; then
        "${compose[@]}" run --no-deps --rm -T app sh -ec '
            if [ -n "$(find /srv/photos -mindepth 1 -print -quit)" ]; then
                echo "Recovery photo directory is not empty." >&2
                exit 1
            fi
            tar -C /srv/photos -xf -
        ' < "$photo_archive"
        printf 'Database reached %s in the isolated project %s. Verify records there before reconciliation.\n' "$target" "$project"
        exit 0
    fi
    sleep 2
done
"${compose[@]}" logs --tail=80 db >&2
echo "Recovery was not verified. Check that the base backup precedes the target and that its WAL series is complete." >&2
exit 1
