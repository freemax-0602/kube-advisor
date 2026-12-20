#!/usr/bin/env bash
# The images drop privileges in their official entrypoints. Copy only this
# service's key into tmpfs so its UID never needs write access to the host.
set -euo pipefail
service=$1
shift
case "$service" in postgres|rabbitmq) ;; *) exit 2 ;; esac
install -o "$service" -m 0400 /run/stand-input/server.key /run/stand/server.key
install -o "$service" -m 0444 /run/stand-input/server.crt /run/stand/server.crt
install -o "$service" -m 0444 /run/stand-input/ca.crt /run/stand/ca.crt
if [[ $service == postgres ]]; then
    install -o postgres -m 0400 /run/stand-input/password /run/stand/password
else
    RABBITMQ_DEFAULT_PASS=$(cat /run/stand-input/password)
    export RABBITMQ_DEFAULT_PASS
fi
exec /usr/local/bin/docker-entrypoint.sh "$@"
