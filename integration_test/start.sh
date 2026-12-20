#!/bin/sh
# Only for the approved first deployment to a fresh project.
set -eu
cd "$(dirname "$0")"
unset COMPOSE_FILE COMPOSE_PROJECT_NAME TEST_DB_PASSWORD TEST_ADMIN_PASSWORD
python3 -B validate.py
project=asysia-inventree-test
containers=$(docker ps -aq --filter "label=com.docker.compose.project=$project")
volumes=$(docker volume ls -q --filter "name=${project}_")
networks=$(docker network ls -q --filter "name=${project}_")
if [ -n "$containers$volumes$networks" ]; then
    echo "Existing test project resources detected. Refusing first-run setup." >&2
    exit 1
fi
python3 -B - <<'PY'
import os
import secrets
import socket
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 18419))
with os.fdopen(os.open('.env', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
    for key in ('TEST_DB_PASSWORD', 'TEST_ADMIN_PASSWORD'):
        print(key, '=', secrets.token_hex(24), sep='', file=f)
PY
compose() {
    docker compose -p asysia-inventree-test --env-file .env -f compose.yaml "$@"
}
compose config --quiet
compose build web
compose up -d --wait db cache
compose run --rm web invoke migrate
compose run --rm web python src/backend/InvenTree/manage.py shell -c 'exec(open("/opt/checks/seed.py").read())'
compose run --rm web invoke static
compose up -d --no-build web worker proxy
compose ps
