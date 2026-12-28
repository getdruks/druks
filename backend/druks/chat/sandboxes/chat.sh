#!/bin/sh
set -eu
# Docker templates build as root without sudo; exe sandboxes build as a user with sudo.
as_root=""
[ "$(id -u)" -eq 0 ] || as_root="sudo -E"
$as_root mkdir -p /opt/druks-chat
# Each adapter bundles its own CLI, so chat and runs carry two versions of Claude Code and
# of Codex.
$as_root npm install --prefix /opt/druks-chat --omit=dev --no-audit --no-fund \
    @agentclientprotocol/claude-agent-acp@0.118.1 @agentclientprotocol/codex-acp@2.16.1 \
    @agentclientprotocol/sdk@1.4.0
