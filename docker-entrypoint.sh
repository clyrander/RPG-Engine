#!/bin/sh
# Ensure the mounted data volume is writable, then drop root privileges.
set -e

if [ "$(id -u)" = "0" ]; then
    mkdir -p "${DATA_DIR:-/app/data}"
    chown -R appuser:appuser "${DATA_DIR:-/app/data}"
    exec setpriv --reuid=appuser --regid=appuser --init-groups "$@"
fi

exec "$@"
