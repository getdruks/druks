#!/bin/sh
# Druks builds the image of the rig from the copy of this script on the default branch.
# Postgres and Redis have the versions of deploy/compose.dev.yaml. uv has the version of the
# Dockerfile. Node has the version of the frontend checks in CI.
set -eu
export DEBIAN_FRONTEND=noninteractive
# A docker template builds as root without sudo. An exe template builds as a user with sudo.
as_root=""
[ "$(id -u)" -eq 0 ] || as_root="sudo -E"

# Ubuntu has only Redis 7. Redis 8.2 comes from the apt repository of Redis.
. /etc/os-release
curl -fsSL https://packages.redis.io/gpg | $as_root tee /etc/apt/keyrings/redis.asc > /dev/null
echo "deb [signed-by=/etc/apt/keyrings/redis.asc] https://packages.redis.io/deb $VERSION_CODENAME main" \
    | $as_root tee /etc/apt/sources.list.d/redis.list > /dev/null
# Ubuntu has only Node 18. Node 22 comes from the apt repository of NodeSource.
curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key \
    | $as_root tee /etc/apt/keyrings/nodesource.asc > /dev/null
echo "deb [signed-by=/etc/apt/keyrings/nodesource.asc] https://deb.nodesource.com/node_22.x nodistro main" \
    | $as_root tee /etc/apt/sources.list.d/nodesource.list > /dev/null
$as_root apt-get update
$as_root apt-get install -y --no-install-recommends \
    postgresql-16 'redis-server=6:8.2.*' 'redis-tools=6:8.2.*' nodejs shellcheck
# start.sh runs Postgres as the user of the rig. On a rig that starts its services at boot,
# the cluster of the package would hold the same port.
$as_root pg_dropcluster --stop 16 main

curl -LsSf https://astral.sh/uv/0.10.9/install.sh | $as_root env UV_INSTALL_DIR=/usr/local/bin sh
