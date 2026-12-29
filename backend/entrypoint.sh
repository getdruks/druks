#!/bin/sh
# The entrypoint of the Druks image. With SECRETS_PROXY_CA, which Drukbox gives a box that
# sends its HTTPS through the secrets proxy, it installs that certificate first. Else it
# only runs the command, as any user.
set -eu

if [ -n "${SECRETS_PROXY_CA:-}" ]; then
    if ! printf '%s' "$SECRETS_PROXY_CA" | base64 -d > /usr/local/share/ca-certificates/drukbox.crt; then
        echo "druks-entrypoint: SECRETS_PROXY_CA is not base64, or this user cannot write the certificate. Give the certificate as base64, and run the container as root." >&2
        exit 1
    fi
    if ! update-ca-certificates > /dev/null; then
        echo "druks-entrypoint: update-ca-certificates failed. Run the container as root." >&2
        exit 1
    fi
fi

exec "$@"
