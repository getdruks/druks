#!/bin/sh
# rig: move work between this box and the rig of the run. Run it inside the repository.
#
#   rig push           copy the work to the rig, uncommitted and untracked files included
#   rig pull           bring back the files that commands changed on the rig
#   rig run COMMAND    push, run COMMAND on the rig, pull, exit with COMMAND's code
#
# `ssh rig COMMAND` runs a command on the rig with no copy. Ignored files, such as the caches
# that a command builds, stay where they are.
set -eu

index=""
patch=""
trap 'rm -f "$index" "$patch"' EXIT

commit() {
    git -c user.name=druks -c user.email=druks@localhost commit-tree "$1" -m "$2"
}

push() {
    # The snapshot takes every file through a scratch index. The agent's own index stays as
    # it is. A repository with no index yet starts from an empty one.
    index=$(mktemp)
    cp "$(git rev-parse --git-path index)" "$index" 2> /dev/null || rm -f "$index"
    GIT_INDEX_FILE="$index" git add --all
    tree=$(GIT_INDEX_FILE="$index" git write-tree)
    git push --quiet --force rig:. "$(commit "$tree" snapshot):refs/druks/snapshot"
    # The commands that read git find the snapshot at the rig's HEAD.
    ssh rig 'git checkout --quiet --force --detach refs/druks/snapshot'
}

pull() {
    # `rig run` calls pull in a list, where `set -e` stops nothing. Each step thus returns
    # its own failure.
    patch=$(mktemp)
    ssh rig 'git add --all && git diff --cached --binary HEAD' > "$patch" || return
    if [ -s "$patch" ]; then
        git apply --whitespace=nowarn "$patch" || return
    fi
    # The rig's HEAD now holds what this box holds. The next pull then brings only later
    # changes.
    ssh rig 'git update-ref --no-deref HEAD "$(git -c user.name=druks -c user.email=druks@localhost commit-tree "$(git write-tree)" -m pulled)"'
}

cd "$(git rev-parse --show-toplevel)"
# One copy runs at a time. A push replaces the files that a running `rig run` works on.
exec 9> "$(git rev-parse --git-path druks-rig.lock)"
flock 9
case "${1:-}" in
    push)
        push
        ;;
    pull)
        pull
        ;;
    run)
        [ $# -eq 2 ] || { echo "usage: rig run 'COMMAND'" >&2; exit 2; }
        push
        code=""
        ssh rig "$2" || code=$?
        # The command's failure goes before the failure of the pull.
        pull || exit "${code:-$?}"
        exit "${code:-0}"
        ;;
    *)
        echo "usage: rig push | rig pull | rig run 'COMMAND'" >&2
        exit 2
        ;;
esac
