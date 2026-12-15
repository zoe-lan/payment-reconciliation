# Backup and restore

The system keeps its data in two places: the PostgreSQL database (runs, decisions, results, audit trail,
accounts) and the file store (every uploaded input and every file the engine produced). A backup holds both,
taken together, so a restore brings back a consistent system.

## What a backup contains

`scripts/backup.sh` writes one folder per backup, named by date and time:

```
backups/20261215-020000/
├── database.dump    pg_dump, custom format (compressed; restored with pg_restore)
├── files.tar.gz     the file store: stored inputs and engine outputs
└── SHA256SUMS       checksums of the two files
```

The folder is written as `<name>.partial` and renamed only when everything is written, so an interrupted
backup never looks complete. Backups older than 30 days are deleted at the end of each run
(`BACKUP_KEEP_DAYS` changes the period). Keep a copy outside the server as well, for example by syncing the
`backups/` folder to other storage: a backup on the same disk does not protect against losing the disk.

## Taking a backup (Docker)

From the repository folder, with the system running:

```bash
scripts/backup.sh                 # into ./backups
scripts/backup.sh /mnt/backups    # or another folder
```

`pg_dump` takes a consistent snapshot while the system is in use. Stored inputs never change once written
(each is named by its checksum) and engine outputs are written once per run, so copying them while the system
runs is safe. The working, cache and export folders of the file store are left out: they are rebuilt when
needed.

### Every night

A cron entry on the host, for example at 02:00:

```cron
0 2 * * * cd /opt/payment-reconciliation && scripts/backup.sh /mnt/backups >>/var/log/recon-backup.log 2>&1
```

## Restoring (Docker)

A restore replaces everything in the system with the backup. It goes into an empty database: the database is
restored in one transaction that stops at the first error, so restoring into a database that still holds data
fails and changes nothing.

```bash
docker compose stop web worker demo-loader                    # nobody uses the system meanwhile
docker compose exec db dropdb --username=recon recon          # empty the database
docker compose exec db createdb --username=recon recon
scripts/restore.sh backups/20261215-020000                    # checks the checksums, then restores
docker compose up -d                                          # start again
```

The script checks `SHA256SUMS` first and stops if either file differs from when it was written. After the
restore, sign in and open the latest settlement date: its status, results and Outstanding Report are as they
were when the backup was taken.

## Other installations

The scripts run the database and file commands through four settings, so they work outside Docker too:

| Setting | Default (Docker) | Example elsewhere |
|---|---|---|
| `PG_DUMP` | `docker compose exec -T db pg_dump --username=recon --dbname=recon` | `pg_dump --dbname=postgresql://recon@dbhost/recon` |
| `FILES_TAR` | `docker compose exec -T web tar -czf - -C /data $SKIP storage` (`$SKIP`: the working, cache and export folders) | `tar -czf - -C /srv/recon storage` |
| `PG_RESTORE` | `docker compose exec -T db pg_restore --username=recon --dbname=recon` | `pg_restore --dbname=postgresql://recon@dbhost/recon` |
| `FILES_UNTAR` | `docker compose run --rm -T --no-deps web tar -xzf - -C /data` | `tar -xzf - -C /srv/recon` |

Use a `pg_dump` and `pg_restore` of the same major version as the server (PostgreSQL 16 here): a newer
`pg_dump` writes settings that an older server rejects on restore, such as `transaction_timeout`. The Docker
defaults run the tools inside the database container, so they always match. The commands are split on spaces,
so paths in them must not contain spaces.

## How it is tested

`tests/integration/test_backup_restore.py` runs in the CI PostgreSQL job, with `pg_dump` and `pg_restore` run
inside the PostgreSQL container (`TEST_PG_CLIENT=docker exec -i <container>`) as in the Docker setup. It
migrates and fills a database, backs it up with `scripts/backup.sh`, restores it into a new empty database with
`scripts/restore.sh`, and checks that `flask db check` finds the schema up to date, that every table has the same
number of rows, that the files come back unchanged, that a backup past the retention period is deleted, that a
second restore into the now non-empty database fails without changing it, and that a backup whose checksums do
not match is refused. Run locally without `TEST_PG_CLIENT`, it uses the installed client tools and is skipped
when their version does not match the server's.
