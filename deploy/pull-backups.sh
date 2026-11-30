#!/usr/bin/env bash
set -euo pipefail

: "${BACKUP_SSH_HOST:?}"
: "${BACKUP_REMOTE_DIRECTORY:?}"
: "${BACKUP_LOCAL_DIRECTORY:?}"
: "${BACKUP_IDENTITY:?}"
umask 077
mkdir -p -- "$BACKUP_LOCAL_DIRECTORY"
exec 9>"$BACKUP_LOCAL_DIRECTORY/.pull.lock"
flock -n 9 || exit 0
work=$(mktemp -d "$BACKUP_LOCAL_DIRECTORY/.pull.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT

verify() {
    age -d -i "$BACKUP_IDENTITY" "$1" | tar -C "$work" -xf - -- database.dump photos.tar SHA256SUMS
    (cd "$work" && sha256sum --strict -c SHA256SUMS && tar -tf photos.tar >/dev/null)
    rm -f -- "$work"/{database.dump,photos.tar,SHA256SUMS}
}

if [[ $# == 2 && $1 == --verify ]]; then
    verify "$2"
    exit
fi
printf -v remote_dir '%q' "$BACKUP_REMOTE_DIRECTORY"
ssh -o BatchMode=yes "$BACKUP_SSH_HOST" "find $remote_dir -maxdepth 1 -type f -name 'ganjineh-*.tar.age' -printf '%f\\n'" > "$work/list"
while IFS= read -r name; do
    [[ "$name" =~ ^ganjineh-[0-9]{8}T[0-9]{6}Z\.tar\.age$ ]] || continue
    [[ ! -e "$BACKUP_LOCAL_DIRECTORY/$name" ]] || continue
    scp -q -o BatchMode=yes "$BACKUP_SSH_HOST:$BACKUP_REMOTE_DIRECTORY/$name" "$work/$name"
    verify "$work/$name"
    mv -T -- "$work/$name" "$BACKUP_LOCAL_DIRECTORY/$name"
    printf 'Verified %s\n' "$name"
done < "$work/list"
