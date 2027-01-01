#!/bin/sh
# Starts a throwaway Postgres 18 for the tests and the parity checks, with the real migrations in `template_cs`, and
# prints the line that names it to them. `postgres.sh stop` removes it.
#   eval "$(blood/parity/gtfs/postgres.sh)"
set -eu
name=blood-gtfs-pg
if [ "${1:-}" = stop ]; then
    docker rm -f "$name" >/dev/null
    exit
fi
repo=$(cd "$(dirname "$0")/../../.." && pwd)
if ! docker inspect "$name" >/dev/null 2>&1; then
    docker run -d --rm --name "$name" -e POSTGRES_PASSWORD="$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')" \
        -p 127.0.0.1::5432 --shm-size 512m postgres:18 >/dev/null
fi
password=$(docker exec "$name" printenv POSTGRES_PASSWORD)
server="postgresql://postgres:$password@$(docker port "$name" 5432)"
# The image restarts Postgres once while it sets up, and listens on TCP only after that.
until docker exec "$name" pg_isready -q -h 127.0.0.1; do sleep 0.2; done
if ! docker exec "$name" psql -qAt -U postgres -lqt | grep -q '^template_cs|'; then
    docker exec "$name" psql -q -U postgres -c 'CREATE DATABASE template_cs'
    (cd "$repo" && DATABASE_URL="$server/template_cs" uv run --frozen alembic upgrade head >&2)
fi
echo "export CS_TEST_POSTGRES='$server'"
