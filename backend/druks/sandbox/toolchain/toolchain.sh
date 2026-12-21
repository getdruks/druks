#!/bin/sh
# The agent toolchain: git, gh, node, Claude Code, Codex, opencode and pi, at the
# versions in the package-lock.json beside this script. The sandbox image runs it, and
# Druks runs it before the setup of every template of an agent's or chat's box. Each
# step checks first. A box whose image brings a tool of its own keeps that version. An
# image that this script built gets the versions of the lock beside this copy of it.
# Every tool goes to a system path, never to $HOME: the template builds as one user,
# and the agent logs in as another.
set -eu
# Drukbox's template builders run the script as root. A user with sudo can run it too.
as_root=""
[ "$(id -u)" -eq 0 ] || as_root="sudo"
apt_get="$as_root env DEBIAN_FRONTEND=noninteractive apt-get"
here=$(cd "$(dirname "$0")" && pwd)
# A shell that is not a login shell can lack /usr/local/bin, where images keep their tools.
export PATH="/usr/local/sbin:/usr/local/bin:$PATH"

is_missing() {
    for tool in "$@"; do
        command -v "$tool" >/dev/null 2>&1 || return 0
    done
    return 1
}

if is_missing curl file git gpg jq make; then
    $apt_get update
    $apt_get install -y --no-install-recommends \
        build-essential ca-certificates curl file git gnupg jq
fi

if is_missing node || ! node -e 'process.exit(+(Number(process.versions.node.split(".")[0]) < 22))'; then
    curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key -o "$here/nodesource.key"
    $as_root install -d -m 0755 /etc/apt/keyrings
    $as_root gpg --dearmor --yes -o /etc/apt/keyrings/nodesource.gpg "$here/nodesource.key"
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_22.x nodistro main" \
        | $as_root tee /etc/apt/sources.list.d/nodesource.list >/dev/null
    $apt_get update
    $apt_get install -y --no-install-recommends nodejs
fi

if is_missing gh; then
    $as_root curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        -o /usr/share/keyrings/githubcli-archive-keyring.gpg
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        | $as_root tee /etc/apt/sources.list.d/github-cli.list >/dev/null
    $apt_get update
    $apt_get install -y --no-install-recommends gh
fi

# The pi harness loads the MCP adapter from this path.
adapter=/usr/lib/node_modules/pi-mcp-adapter
lock=/opt/druks-harnesses/package-lock.json
if is_missing claude codex opencode pi \
    || { [ -f "$lock" ] && ! cmp -s "$here/package-lock.json" "$lock"; }; then
    $as_root install -d /opt/druks-harnesses
    $as_root cp "$here/package.json" "$here/package-lock.json" /opt/druks-harnesses/
    $as_root npm ci --prefix /opt/druks-harnesses --cache "$here/npm-cache" --no-audit --no-fund
    # npm installs an OpenCode of about 260 MB for each kind of Linux. The install script of
    # @opencode/cli already linked the one that runs here into its own folder.
    $as_root rm -rf "$here/npm-cache" /opt/druks-harnesses/node_modules/@opencode/cli-*
    for tool in claude codex opencode pi; do
        is_missing "$tool" || continue
        $as_root ln -s "/opt/druks-harnesses/node_modules/.bin/$tool" /usr/local/bin/
    done
elif [ ! -f "$adapter/index.ts" ]; then
    version=$(node -p "require('$here/package-lock.json').packages['node_modules/pi-mcp-adapter'].version")
    $as_root npm install --prefix /opt/druks-harnesses --no-audit --no-fund --no-package-lock "pi-mcp-adapter@$version"
fi
if [ ! -f "$adapter/index.ts" ]; then
    $as_root install -d /usr/lib/node_modules
    $as_root ln -sfn /opt/druks-harnesses/node_modules/pi-mcp-adapter "$adapter"
fi
test -f "$adapter/index.ts"
