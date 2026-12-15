#!/bin/sh
# Back up the database and the file store into BACKUP_DIR/<YYYYmmdd-HHMMSS>/:
#   database.dump   pg_dump in custom format (restore with scripts/restore.sh)
#   files.tar.gz    the file store: stored inputs and engine outputs
#   SHA256SUMS      checksums, verified before a restore
# Backups older than BACKUP_KEEP_DAYS days (default 30) are then deleted.
#
# Usage:  scripts/backup.sh [BACKUP_DIR]          (default: ./backups)
#
# The defaults fit the Docker installation (docker-compose.yml) and run from the repository folder. For another
# installation, set PG_DUMP (a pg_dump command with its connection) and FILES_TAR (a command that writes a
# gzipped tar of the file store to standard output). Nightly runs and the restore steps: docs/backup.md.
set -eu

BACKUP_DIR=${1:-${BACKUP_DIR:-backups}}
KEEP_DAYS=${BACKUP_KEEP_DAYS:-30}
PG_DUMP=${PG_DUMP:-docker compose exec -T db pg_dump --username=recon --dbname=recon}
# Working, cache and export folders are rebuilt when needed, so only stored inputs and engine outputs are kept
SKIP="--exclude=storage/tmp --exclude=storage/work --exclude=storage/cache --exclude=storage/exports"
FILES_TAR=${FILES_TAR:-docker compose exec -T web tar -czf - -C /data $SKIP storage}

sha256() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum "$@"; else shasum -a 256 "$@"; fi
}

stamp=$(date +%Y%m%d-%H%M%S)
target="$BACKUP_DIR/$stamp"
partial="$target.partial"
mkdir -p "$partial"

# The commands are written as plain words (no quoting inside them), so they are split on spaces on purpose.
# shellcheck disable=SC2086
$PG_DUMP --format=custom --no-owner --no-privileges >"$partial/database.dump"
# shellcheck disable=SC2086
$FILES_TAR >"$partial/files.tar.gz"
(cd "$partial" && sha256 database.dump files.tar.gz >SHA256SUMS)

# Only a complete backup gets its final name
mv "$partial" "$target"
echo "Backup written: $target"

# Retention: complete backups older than KEEP_DAYS days, and partial ones left by a failed run
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*-[0-9]*' ! -name '*.partial' \
    -mtime +"$KEEP_DAYS" -print -exec rm -rf {} + | sed 's/^/Deleted (older than retention): /'
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '*.partial' -mtime +0 -exec rm -rf {} +
