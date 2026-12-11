#!/bin/sh
set -eu
# Docker templates build as root without sudo; exe sandboxes build as a user with sudo.
as_root=""
[ "$(id -u)" -eq 0 ] || as_root="sudo -E"
$as_root mkdir -p /opt/druks-chat
# The Codex adapter bundles its own Codex, so chat and runs carry two Codex versions.
$as_root npm install --prefix /opt/druks-chat --omit=dev --no-audit --no-fund \
    @agentclientprotocol/claude-agent-acp@0.79.0 @agentclientprotocol/codex-acp@1.13.1 \
    @agentclientprotocol/sdk@1.4.0
