#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."

action=${1:-up}
instance=${2:-default}
port=${3:-8443}
[[ "$instance" =~ ^[a-z0-9][a-z0-9-]*$ && "$port" =~ ^[0-9]{2,5}$ ]] || {
    echo "Usage: deploy/demo.sh {up|stop|down} [instance] [https-port]" >&2
    exit 2
}
umask 077
mkdir -p .deploy
config=".deploy/demo-${instance}.env"
if [[ ! -f "$config" ]]; then
    if [[ "$action" != up ]]; then
        echo "Demo instance not found." >&2
        exit 2
    fi
    {
        printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)"
        printf 'POSTGRES_MIGRATION_PASSWORD=%s\n' "$(openssl rand -hex 24)"
        printf 'POSTGRES_WEB_PASSWORD=%s\n' "$(openssl rand -hex 24)"
        printf 'DJANGO_SECRET_KEY=%s\n' "$(openssl rand -hex 40)"
        printf 'HTTPS_PORT=%s\n' "$port"
        printf '%s\n' SHOP_HOST=localhost BIND_ADDRESS=127.0.0.1 POSTGRES_DB=ganjineh_demo GANJINEH_DEMO=1
    } > "$config"
fi
export SHOP_HOST=localhost BIND_ADDRESS=127.0.0.1 POSTGRES_DB=ganjineh_demo GANJINEH_DEMO=1
export HTTPS_PORT="$(sed -n 's/^HTTPS_PORT=//p' "$config")"
compose=(docker compose --env-file "$config" --project-name "ganjineh-demo-${instance}")
case "$action" in
    up)
        for key in POSTGRES_MIGRATION_PASSWORD POSTGRES_WEB_PASSWORD; do
            if ! grep -q "^${key}=" "$config"; then
                printf '%s=%s\n' "$key" "$(openssl rand -hex 24)" >> "$config"
            fi
        done
        export COMPOSE_PROJECT_NAME="ganjineh-demo-${instance}"
        "${compose[@]}" build app
        SHOP_ENV="$config" deploy/migrate.sh
        "${compose[@]}" run --no-deps --rm -T migrate python manage.py seed_demo
        "${compose[@]}" up -d --wait
        printf 'Demo URL: https://localhost:%s\n' "$(sed -n 's/^HTTPS_PORT=//p' "$config")"
        printf '%s\n' 'Username: manager' 'Password: DemoGanjineh2026!'
        ;;
    stop|down) "${compose[@]}" "$action" ;;
    *) echo "Use up, stop or down." >&2; exit 2 ;;
esac
