#!/usr/bin/env bash
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
backup=$(mktemp -d "$root/backups/pg-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
pg=(docker compose exec -T --user postgres postgresql)
"${pg[@]}" pg_dump --format=custom --create --dbname="${1:?Supply the target database name}" > "$backup/database.dump"
"${pg[@]}" pg_dumpall --globals-only --no-role-passwords > "$backup/globals.sql"
"${pg[@]}" pg_restore --list < "$backup/database.dump" > "$backup/contents.txt"
(cd "$backup" && sha256sum database.dump globals.sql contents.txt > SHA256SUMS)
touch "$backup/COMPLETE"
printf '%s\n' "$backup"
