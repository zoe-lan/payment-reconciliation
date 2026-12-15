#!/bin/sh
# Restore a backup made by scripts/backup.sh into an EMPTY database and file store.
#
# Usage:  scripts/restore.sh BACKUP_FOLDER          e.g. scripts/restore.sh backups/20261215-020000
#
# The checksums are verified first. The database is restored in one transaction and stops at the first error,
# so a database that is not empty is left unchanged. The defaults fit the Docker installation; for another
# installation set PG_RESTORE (a pg_restore command with its connection) and FILES_UNTAR (a command that reads
# a gzipped tar from standard input into the folder that holds the file store). Steps: docs/backup.md.
set -eu

source_dir=${1:?Usage: scripts/restore.sh BACKUP_FOLDER}
PG_RESTORE=${PG_RESTORE:-docker compose exec -T db pg_restore --username=recon --dbname=recon}
FILES_UNTAR=${FILES_UNTAR:-docker compose run --rm -T --no-deps web tar -xzf - -C /data}

sha256_check() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum -c "$@"; else shasum -a 256 -c "$@"; fi
}

for name in database.dump files.tar.gz SHA256SUMS; do
    if [ ! -f "$source_dir/$name" ]; then
        echo "Not a complete backup: $source_dir/$name is missing." >&2
        exit 1
    fi
done
(cd "$source_dir" && sha256_check SHA256SUMS)

# The commands are written as plain words (no quoting inside them), so they are split on spaces on purpose.
# shellcheck disable=SC2086
$PG_RESTORE --no-owner --no-privileges --single-transaction --exit-on-error <"$source_dir/database.dump"
echo "Database restored from $source_dir"
# shellcheck disable=SC2086
$FILES_UNTAR <"$source_dir/files.tar.gz"
echo "Files restored from $source_dir"
