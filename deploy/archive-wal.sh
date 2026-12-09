#!/bin/sh
set -eu
umask 077

source=$1
destination="/wal-archive/$2"
if [ -e "$destination" ]; then
    cmp -s "$source" "$destination"
    exit
fi

partial=$(mktemp /wal-archive/.wal.XXXXXXXX)
trap 'rm -f -- "$partial"' EXIT
cp -- "$source" "$partial"
sync "$partial"
if ! ln -- "$partial" "$destination"; then
    cmp -s "$source" "$destination"
fi
sync -f /wal-archive
