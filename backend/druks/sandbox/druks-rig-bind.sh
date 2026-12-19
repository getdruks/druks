#!/bin/sh
# Bind an agent's box to the rig of its run. A tailcat tunnel carries the binding. It needs no
# account and no root. Each step runs on the machine that it names.
#
#   druks-rig-bind key              on the box: print a new client key
#   druks-rig-bind serve KEY        on the rig: accept KEY only, and print the rig's address
#   druks-rig-bind connect ADDRESS  on the box: make `ssh rig` reach ADDRESS
#   druks-rig-bind door             on the rig: run the command of an SSH session
set -eu

dir=$HOME/.druks
repo=$HOME/work/repo

install() {
    [ -x "$dir/tailcat" ] && return
    version=0.8.0
    # The checksums of the release's Linux archives.
    case $(uname -m) in
        x86_64) arch=amd64 sum=46a243659c28249f42702ecad4af136a388d5c8f7a77a7eaaa77f98495d5ba61 ;;
        aarch64 | arm64) arch=arm64 sum=15146751ae42730c93fa13ebf609c462c8d167bcfda0b67f8f9c337eb4981e99 ;;
        *) echo "tailcat has no build for $(uname -m)" >&2; exit 1 ;;
    esac
    file=tailcat_${version}_linux_$arch.tar.gz
    mkdir -p "$dir"
    curl -fsSL -o "$dir/$file" "https://github.com/tailscale/tailcat/releases/download/v$version/$file"
    echo "$sum  $dir/$file" | sha256sum -c - > /dev/null
    tar -xzf "$dir/$file" -C "$dir" tailcat
    rm "$dir/$file"
}

case "${1:-}" in
    key)
        install
        "$dir/tailcat" genkey --client --force --key="$dir/rig.private.json"
        ;;
    serve)
        install
        # The server of an earlier binding stops. Its address and the key that it accepts are old.
        pkill -f "$dir/tailcat --json serve" || true
        mkdir -p "$repo"
        git init -q "$repo"
        rm -f "$dir/rig.json"
        # The server outlives this SSH session.
        setsid nohup "$dir/tailcat" --json serve --allow="$2" --log no-auth-ssh -- "$0" door \
            > "$dir/rig.json" 2>> "$dir/rig-serve.log" < /dev/null &
        for _ in $(seq 60); do
            [ -s "$dir/rig.json" ] && break
            sleep 0.5
        done
        jq -er .listenAddr "$dir/rig.json"
        ;;
    connect)
        # A connection that is still open goes to the rig of an earlier binding.
        ssh -O exit rig 2> /dev/null || true
        mkdir -p "$HOME/.ssh"
        chmod 700 "$HOME/.ssh"
        # The tunnel checks the rig's key, which the address holds. SSH's own check of the
        # host key adds nothing. A tunnel that drops closes no session. Without the keepalive,
        # `ssh rig` then waits forever. The keepalive starts after the rig's first answer, and
        # ConnectTimeout limits the wait for that answer.
        #
        # All commands share one connection. With a tunnel for each command, the tunnel of a
        # second command stalls the first one, because both have the same key.
        cat > "$dir/rig_ssh_config" << EOF
Host rig
  ProxyCommand $dir/tailcat --key=$dir/rig.private.json $2 22
  StrictHostKeyChecking no
  UserKnownHostsFile /dev/null
  LogLevel ERROR
  ConnectTimeout 30
  ServerAliveInterval 30
  ControlMaster auto
  ControlPath $dir/rig.sock
  ControlPersist yes
EOF
        include="Include $dir/rig_ssh_config"
        config=$HOME/.ssh/config
        if ! grep -qxF "$include" "$config" 2> /dev/null; then
            # The Include goes first. Below a Host line, it applies to that host only.
            { echo "$include"; cat "$config" 2> /dev/null || true; } > "$config.new"
            mv "$config.new" "$config"
            chmod 600 "$config"
        fi
        # Open the shared connection now. Two first commands at the same time would open a
        # tunnel each.
        ssh rig true
        ;;
    door)
        # tailcat runs the door for each SSH session, with the command in
        # SSH_ORIGINAL_COMMAND.
        cd "$repo"
        exec sh -c "${SSH_ORIGINAL_COMMAND:-true}"
        ;;
    *)
        echo "druks-rig-bind: unknown step '${1:-}'" >&2
        exit 2
        ;;
esac
