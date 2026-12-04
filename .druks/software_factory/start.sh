#!/bin/sh
# The build agent runs this on the rig after each call of provision_rig, so each step is safe
# to run again. It starts Postgres and Redis at the URLs that the suite uses by default, and it
# installs the dependencies of this checkout.
set -eu

pg=/usr/lib/postgresql/16/bin
data=$HOME/postgres
# The rig holds no secrets, and Postgres listens on localhost only, so the druks user needs
# no password.
[ -d "$data" ] || "$pg/initdb" --pgdata="$data" --username=druks --auth=trust --locale=C.UTF-8 > /dev/null
# The socket folder of the package belongs to the postgres user.
"$pg/pg_ctl" --pgdata="$data" status > /dev/null \
    || "$pg/pg_ctl" --pgdata="$data" --log="$data/server.log" --options="-k /tmp" --silent --wait start
"$pg/psql" --host=localhost --username=druks --dbname=druks_test --command='SELECT 1' > /dev/null 2>&1 \
    || "$pg/createdb" --host=localhost --username=druks druks_test
redis-cli ping > /dev/null 2>&1 || redis-server --daemonize yes --save ''

uv sync --locked
uv pip install -e backend/tests/druks-field_notes
npm --prefix frontend ci
