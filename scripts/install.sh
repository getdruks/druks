#!/usr/bin/env bash
# Druks installer — the only thing you fetch on a fresh box.
#
# Non-interactive and idempotent: re-run any time to pull a fresh
# compose.yaml + new images; re-running is also the upgrade path.
# Deployment configuration lives in druks.toml; ``druks setup`` (run from the
# backend image) creates it and renders .env with generated secrets. When
# everything needed to boot is present the same run migrates the DB (out of
# band, once — never on boot), brings the stack up, builds the sandbox
# templates and runs ``druks doctor``. Otherwise it prints the remaining
# checklist and exits. GitHub and the coding CLIs connect from the dashboard
# after boot, never here.
#
# Usage:
#
#   curl -fsSL https://druks.ai/install.sh | bash
#
# Env knobs:
#   DRUKS_INSTALL_DIR     default ~/druks
#   DRUKS_REPO            default getdruks/druks — GitHub repository to fetch
#                         deploy files from
#   DRUKS_CHANNEL         stable, the latest release, or main, every commit. A
#                         new installation defaults to stable. Later runs keep
#                         the channel
#   DRUKS_REF             one exact version for this run in place of the channel —
#                         tag or full SHA to fetch deploy files from
#   DRUKS_TAG             image tag to pull/run; defaults to the v* DRUKS_REF,
#                         sha-<DRUKS_REF> for a full SHA, or latest for main
#   DRUKS_PROVIDER        default docker — sandbox provider on the first run,
#                         which picks the install shape: `docker` local, `exe`
#                         exe.dev + tailnet, any other name generic remote. Drukbox
#                         validates it. Ignored after druks.toml exists.
#   DRUKS_SKIP_PULL       set to skip the backend image pull and docker compose
#                         pull, so DRUKS_TAG can name an image you built. Compose
#                         still pulls the images that are missing.
#   DRUKS_APP_SERVER      set to run the apps that do not ship with Druks in the
#                         app server, which changes them with no restart. Later runs
#                         keep it. Not for the docker-sbx provider.

set -euo pipefail

need() { command -v "$1" >/dev/null 2>&1 || { echo "missing prerequisite: $1" >&2; exit 1; }; }

fetch_from_repo() {
  local path="$1" out="$2"
  # GitHub's file host answers 503 now and then, such as right after a push.
  curl -fsSL --retry 5 "https://raw.githubusercontent.com/$REPO/$REF/$path" -o "$out.tmp"
  mv "$out.tmp" "$out"
}

set_env_var() {
  local key="$1" value="$2"
  if grep -q "^${key}=" .env; then
    sed "s|^${key}=.*|${key}=${value}|" .env > .env.tmp
    mv .env.tmp .env
    chmod 600 .env
  else
    printf '%s=%s\n' "$key" "$value" >> .env
  fi
}

# A release installs with its own installer, because this one can be newer.
install_latest_release() {
  # GitHub redirects to the page of the release, which ends in its tag.
  RELEASE_URL=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "https://github.com/$REPO/releases/latest")
  RELEASE="${RELEASE_URL##*/}"
  if [[ "$RELEASE" != v* ]]; then
    echo "$REPO has no release. Set DRUKS_CHANNEL=main, or DRUKS_REF to a full SHA." >&2
    exit 1
  fi
  echo "→ installing Druks $RELEASE"
  install_rc=0
  curl -fsSL "https://raw.githubusercontent.com/$REPO/$RELEASE/scripts/install.sh" \
    | DRUKS_REF="$RELEASE" bash || install_rc=$?
  # The installer of an older release does not save the channel.
  if [ "$install_rc" = 0 ]; then
    cd "$INSTALL_DIR"
    set_env_var DRUKS_CHANNEL stable
  elif [ "$CURRENT_CHANNEL" = "main" ]; then
    cd "$INSTALL_DIR"
    set_env_var DRUKS_CHANNEL main
    echo "Druks $RELEASE did not install. It can be older than the database of this installation." >&2
    echo "To go back, run the installer with DRUKS_CHANNEL=main. Do not run docker compose up before that." >&2
  fi
  return "$install_rc"
}

main() {
  INSTALL_DIR="${DRUKS_INSTALL_DIR:-$HOME/druks}"
  REPO="${DRUKS_REPO:-getdruks/druks}"
  need curl
  # The channel that the installation follows. Without a saved one, the image tag
  # tells it: only a release has a v* tag.
  CURRENT_CHANNEL=$(sed -n 's/^DRUKS_CHANNEL=//p' "$INSTALL_DIR/.env" 2>/dev/null || true)
  if [ -z "$CURRENT_CHANNEL" ]; then
    if grep -qs '^DRUKS_TAG=[^v]' "$INSTALL_DIR/.env"; then
      CURRENT_CHANNEL="main"
    else
      CURRENT_CHANNEL="stable"
    fi
  fi
  CHANNEL="${DRUKS_CHANNEL:-$CURRENT_CHANNEL}"
  if [ "$CHANNEL" != "stable" ] && [ "$CHANNEL" != "main" ]; then
    echo "DRUKS_CHANNEL must be stable or main, not $CHANNEL" >&2
    exit 1
  fi

  if [ -n "${DRUKS_REF:-}" ]; then
    REF="$DRUKS_REF"
  elif [ "$CHANNEL" = "main" ]; then
    REF="main"
  else
    install_latest_release
    return
  fi
  SKIP_PULL="${DRUKS_SKIP_PULL:-}"
  # Validated by ``druks setup`` (the single authority on provider names).
  PROVIDER="${DRUKS_PROVIDER:-docker}"

  if [ -n "${DRUKS_TAG:-}" ]; then
    IMAGE_TAG="$DRUKS_TAG"
  elif [[ "$REF" =~ ^[0-9a-f]{40}$ ]]; then
    IMAGE_TAG="sha-$REF"
  elif [[ "$REF" == v* ]]; then
    IMAGE_TAG="$REF"
  else
    IMAGE_TAG="latest"
  fi
  # Each release has a sandbox image. A commit has one only if it changes the image.
  SANDBOX_TAG="latest"
  if [[ "$REF" == v* ]]; then
    SANDBOX_TAG="$REF"
  fi

  need docker
  docker compose version >/dev/null 2>&1 \
    || { echo "missing prerequisite: docker compose plugin" >&2; exit 1; }
  mkdir -p "$INSTALL_DIR"
  cd "$INSTALL_DIR"

  # Compose files. The base holds every service. Always refresh both files.
  # COMPOSE_PROFILES in .env (written below) turns on the hosted services. The
  # docker-sbx overlay loads only for that provider and is inert otherwise.
  echo "→ fetching compose files from $REPO@$REF"
  fetch_from_repo deploy/compose.yaml compose.yaml
  fetch_from_repo deploy/compose.docker-sbx.yaml compose.docker-sbx.yaml

  # compose.override.yaml holds the operator's local services and overrides;
  # COMPOSE_FILE lists it, so it must exist. Seed it once and never touch it
  # again, so nothing the operator adds is lost. INSTALL.md explains it.
  [ -f compose.override.yaml ] \
    || printf '# Host-local Compose overrides. See INSTALL.md.\n' > compose.override.yaml

  # The Caddyfile is bind-mounted by the caddy service (stock image, no baked
  # config), so it refreshes on every re-run.
  echo "→ fetching deploy/caddy/Caddyfile from $REPO@$REF"
  mkdir -p caddy
  fetch_from_repo deploy/caddy/Caddyfile caddy/Caddyfile

  # Containers reach the host at the IPv4 gateway of Docker's bridge network.
  # OrbStack does not use Docker's default address for it. Docker 28 and older
  # can answer without one, and the defaults then hold.
  BRIDGE_SUBNET="172.17.0.0/16"
  BRIDGE_GATEWAY=""
  while read -r SUBNET GATEWAY; do
    if [[ "$SUBNET" == *.*.*.*/* ]]; then
      BRIDGE_SUBNET="$SUBNET"
      BRIDGE_GATEWAY="$GATEWAY"
    fi
  done < <(docker network inspect bridge --format '{{range .IPAM.Config}}{{println .Subnet .Gateway}}{{end}}')

  # The access rules of Postgres. The app server is the one login that connects from
  # the bridge. Postgres runs as a user of its own and does not start when it
  # cannot read the file.
  echo "→ fetching deploy/postgres/pg_hba.conf from $REPO@$REF"
  mkdir -p postgres
  fetch_from_repo deploy/postgres/pg_hba.conf postgres/pg_hba.conf
  echo "host druks_apps druks_apps_server $BRIDGE_SUBNET scram-sha-256" >> postgres/pg_hba.conf
  chmod 0755 postgres
  chmod 0644 postgres/pg_hba.conf

  BACKEND_IMAGE="ghcr.io/getdruks/druks:$IMAGE_TAG"
  if [ -z "$SKIP_PULL" ]; then
    echo "→ pulling $BACKEND_IMAGE"
    docker pull -q "$BACKEND_IMAGE" >/dev/null
  fi

  # Without a gateway, setup writes the default.
  SETUP_ARGS=(--provider "$PROVIDER" --home "$HOME")
  if [ "$PROVIDER" = "docker" ] && [ ! -f druks.toml ] && [ -n "$BRIDGE_GATEWAY" ]; then
    SETUP_ARGS+=(--set "sandbox.proxy_url=http://$BRIDGE_GATEWAY:8880")
  fi

  # TOML setup and .env render. ``druks setup`` decides the required values:
  # exit 0 is boot-ready, exit 3 is gaps. A gaps exit still renders .env. The
  # compose-plane keys below are thus written before each exit path. The
  # fetched compose.yaml and the shape selection in .env always change
  # together. An interrupted upgrade cannot pair the new base with the old
  # selection.
  set +e
  docker run --rm --user "$(id -u):$(id -g)" \
    -v "$INSTALL_DIR:/bootstrap" "$BACKEND_IMAGE" \
    druks setup /bootstrap/.env "${SETUP_ARGS[@]}"
  setup_rc=$?
  set -e
  if [ "$setup_rc" != 0 ] && [ "$setup_rc" != 3 ]; then
    echo "druks setup failed (exit $setup_rc)" >&2
    exit "$setup_rc"
  fi

  # setup rendered the provider from druks.toml — read the artifact so the
  # shape branches below follow the authored configuration.
  PROVIDER=$(sed -n 's/^DEFAULT_HOST_PROVIDER=//p' .env)
  DATA_HOST_DIR=$(sed -n 's/^DRUKS_DATA_HOST_DIR=//p' .env)
  if [ -z "$DATA_HOST_DIR" ]; then
    DATA_HOST_DIR=$(sed -n 's/^DRUKS_DATA_DIR=//p' .env)
  fi
  HARNESS_CONFIG_ROOT=$(sed -n 's/^DRUKS_HARNESS_CONFIG_ROOT=//p' .env)
  mkdir -p "$DATA_HOST_DIR" "$HARNESS_CONFIG_ROOT"

  # Pin the deploy user's uid/gid → the backend containers run as them, not
  # root, so everything written under the mounted data dir stays owned by
  # (and writable to) the deploy user.
  set_env_var DRUKS_UID "$(id -u)"
  set_env_var DRUKS_GID "$(id -g)"
  set_env_var DRUKS_CHANNEL "$CHANNEL"
  set_env_var DRUKS_TAG "$IMAGE_TAG"
  set_env_var DRUKS_SANDBOX_TAG "$SANDBOX_TAG"
  if [ "$(uname -s)" = "Darwin" ]; then
    set_env_var DRUKS_WEB_BIND_HOST "0.0.0.0"
  else
    set_env_var DRUKS_WEB_BIND_HOST "127.0.0.1"
  fi

  # drukbox mounts the Docker socket on every provider: for sandboxes on the
  # docker provider, and for browser-login containers on all providers. The
  # gid of the socket lets the non-root appuser use it. On macOS the host path
  # is a user-owned symlink, but the socket that Docker Desktop mounts into
  # containers has group root. The host gid would give nothing there.
  if [ "$(uname -s)" = "Darwin" ]; then
    set_env_var DRUKS_DOCKER_GID "0"
  else
    set_env_var DRUKS_DOCKER_GID "$(stat -c '%g' /var/run/docker.sock)"
  fi

  # The app server runs the image of web. A run with DRUKS_APP_SERVER turns it on, and each
  # later run moves it to the image of that run. docker-sbx has no secrets proxy,
  # which the app server needs. A tag such as latest can name another image tomorrow, so the
  # setting holds the digest, or the id of an image that no registry has. Druks starts a
  # new app server when the setting changes. Postgres listens on the bridge only for the app server.
  APPS_DATABASE_HOST=""
  if [ "$PROVIDER" != "docker-sbx" ] \
    && { [ -n "${DRUKS_APP_SERVER:-}" ] || grep -q '^DRUKS_APP_SERVER_IMAGE=.' .env; }; then
    APP_SERVER_IMAGE=$(docker image inspect "$BACKEND_IMAGE" \
      --format '{{if .RepoDigests}}{{index .RepoDigests 0}}{{else}}{{.Id}}{{end}}')
    set_env_var DRUKS_APP_SERVER_IMAGE "$APP_SERVER_IMAGE"
    APPS_DATABASE_HOST="${BRIDGE_GATEWAY:-172.17.0.1}"
  fi
  set_env_var DRUKS_APPS_DATABASE_HOST "$APPS_DATABASE_HOST"

  # Shape selection, written to .env. After that, `docker compose` in this
  # directory starts the services of the shape. The `hosted` profile adds the
  # Caddy edge. The `proxy` profile adds the secrets proxy on
  # every provider but docker-sbx, where sbx swaps the placeholders itself.
  # A `docker` box runs without Caddy, with the dashboard on :8001. docker-sbx
  # also layers the overlay, which connects drukbox to the host sandboxd, and
  # enables the SSH gateway. compose.override.yaml loads last, so operator
  # additions win over the repo files, and the installer never overwrites them.
  set_env_var COMPOSE_FILE "compose.yaml:compose.override.yaml"
  case "$PROVIDER" in
    docker)
      set_env_var COMPOSE_PROFILES "proxy"
      ;;
    docker-sbx)
      set_env_var COMPOSE_FILE "compose.yaml:compose.docker-sbx.yaml:compose.override.yaml"
      set_env_var COMPOSE_PROFILES "hosted,gateway"
      # The sbx mounts live in the home directory of the daemon owner. Write
      # the path to .env, and each compose command renders the same mounts,
      # also from sudo or systemd. Create the writable bind sources now. The
      # engine would make them root-owned, and the deploy-uid services could
      # not write the workspaces, the gateway host key, or the sbx settings
      # and cache.
      set_env_var DRUKS_SBX_HOME "$HOME"
      mkdir -p "$HOME/.drukbox/sbx-workspaces" "$HOME/.config/sandboxes" "$HOME/.cache/sandboxes"
      # sandboxd must run before the first compose command. A bind of a
      # missing socket directory makes a root-owned directory there, and that
      # blocks the daemon itself.
      SBX_SOCKET="$HOME/.local/state/sandboxes/sandboxes/sandboxd/sandboxd.sock"
      if [ ! -S "$SBX_SOCKET" ]; then
        echo "docker-sbx: no sandboxd socket at $SBX_SOCKET" >&2
        echo "install docker-sbx, then: sbx login && sbx daemon start -d --policy balanced" >&2
        exit 1
      fi
      ;;
    *)
      set_env_var COMPOSE_PROFILES "hosted,proxy"
      ;;
  esac

  # Retired shape overlays. The installer does not fetch them, and nothing
  # references them after the selection above. Remove stale copies, and an old
  # project directory cannot mix them into the merged configuration.
  rm -f compose.local.yaml compose.remote.yaml

  if [ "$setup_rc" = 3 ]; then
    # Gaps remain. Setup printed the checklist. Re-run when done.
    exit 0
  fi

  if [ -z "$SKIP_PULL" ]; then
    echo "→ docker compose pull"
    docker compose pull
  fi

  # The shared sandbox-keys volume: a fresh named volume mounts root-owned, but
  # the backend runs as the deploy user and must write the per-VM SSH keys here.
  # Chown it to the deploy uid:gid (a root-in-container chown, no host sudo).
  # Run it through compose so compose owns the volume — a raw `docker run -v`
  # creates it unlabeled and every later compose call warns. Idempotent; both
  # shapes (web mounts the volume in either).
  echo "→ chown sandbox-keys volume to $(id -u):$(id -g)"
  docker compose run --rm --user root web \
    chown -R "$(id -u):$(id -g)" /app/sandbox-keys

  # Migrations run out of band, once, before the app serves — never on boot.
  # `run --rm` starts the DB deps, applies the alembic schema, seeds, and exits.
  # Idempotent, so it doubles as the upgrade step.
  echo "→ druks init-db (idempotent)"
  docker compose run --rm web druks init-db

  # drukbox keeps its schema in its own database in the shared Postgres. Alembic
  # creates the schema but never the database, so create it here. Idempotent.
  PG_USER=$(docker compose exec -T postgres printenv POSTGRES_USER)
  echo "→ ensure drukbox database exists"
  docker compose exec -T postgres \
    psql -U "$PG_USER" -d postgres -tc "SELECT 1 FROM pg_database WHERE datname='drukbox'" \
    | grep -q 1 || docker compose exec -T postgres createdb -U "$PG_USER" drukbox

  echo "→ drukbox alembic upgrade (idempotent)"
  docker compose run --rm drukbox .venv/bin/alembic upgrade head

  echo "→ docker compose up -d"
  docker compose up -d
  # A Postgres that kept running still uses the old access rules.
  docker compose exec -T postgres psql -U "$PG_USER" -d postgres -qtc "SELECT pg_reload_conf()" >/dev/null

  # drukbox pulls the sandbox image inside the request that creates a
  # template. A first pull can take longer than that request may. If this
  # pull fails, the install goes on: drukbox pulls again with its own registry
  # credentials, and a locally built image has no registry.
  if [ "$PROVIDER" = "docker" ]; then
    SANDBOX_IMAGE=$(sed -nE "s/^image *= *[\"']([^\"']*)[\"'].*/\1/p" druks.toml)
    if [ -z "$SANDBOX_IMAGE" ]; then
      SANDBOX_IMAGE=$(docker compose config | sed -n 's/^ *DOCKER_DEFAULT_IMAGE: //p' | sort -u)
    fi
    docker pull "$SANDBOX_IMAGE" || true
  fi

  # The template build talks to drukbox. Compose before v5.0.2 cannot wait on
  # a service whose health check is off, so wait on drukbox alone.
  docker compose up -d --wait --wait-timeout 180 drukbox
  # web reads druks.toml once, at start. `up -d` does not recreate web for a change of
  # this mounted file, so a restart applies every druks.toml change of a re-run.
  echo "→ docker compose restart web"
  docker compose restart web
  echo "→ druks sandboxes build"
  docker compose exec -T web druks sandboxes build

  cat <<MSG

------------------------------------------------------------
Stack is up. Finish in the dashboard. Connect a provider under
Settings → Providers. Agent runs require the selected provider credential.
Connect the GitHub App that Druks uses under Settings → Connections.
MSG

  if [ "$PROVIDER" = "docker" ]; then
    cat <<MSG

Dashboard: http://127.0.0.1:8001

Sandboxes run as local Docker containers, driven by the drukbox
service in this compose stack.
------------------------------------------------------------
MSG
  elif [ "$PROVIDER" = "exe" ]; then
    cat <<MSG

Public URLs (once exe.dev port-share is configured):
  https://<your-host>/_external/{github,linear,jira}/events/
  https://<your-host>/
------------------------------------------------------------
MSG
  else
    cat <<MSG

Remote shape ($PROVIDER): configure public ingress and identity per:
  https://github.com/getdruks/druks/tree/main/deploy
------------------------------------------------------------
MSG
  fi

  # doctor's first check posts to web through the webhook host.
  WEB_PORT=$(sed -n 's/^DRUKS_WEB_PORT=//p' .env)
  for _ in $(seq 30); do
    curl -fs --max-time 5 -o /dev/null "http://127.0.0.1:${WEB_PORT:-8001}/health" && break
    sleep 2
  done
  echo "→ druks doctor"
  docker compose exec -T web druks doctor
}

# Inside a function invoked on the last line, a truncated download can never
# execute half a script.
main "$@"
