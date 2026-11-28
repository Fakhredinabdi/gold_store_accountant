#!/bin/sh
set -eu

python manage.py migrate --noinput
python manage.py collectstatic --noinput
if [ "${GANJINEH_DEMO:-0}" = 1 ]; then
    python manage.py seed_demo
fi
set -- --bind 0.0.0.0:8000
if [ "${GUNICORN_UNIX_SOCKET:-0}" = 1 ]; then
    set -- "$@" --bind unix:/srv/run/ganjineh.sock --umask 0o007
fi
exec gunicorn ganjineh.wsgi:application "$@" \
    --workers "${GUNICORN_WORKERS:-2}" --threads 2 --timeout 120
