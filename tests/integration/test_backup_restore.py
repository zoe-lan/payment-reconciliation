"""scripts/backup.sh and scripts/restore.sh against PostgreSQL: a backup restores into an empty database that
matches the migrations and holds the same rows, the files come back unchanged, old backups are deleted, and a
restore into a database that is not empty changes nothing.

Runs where TEST_DATABASE_URL is a PostgreSQL database (the CI PostgreSQL job). pg_dump and pg_restore must be
of the server's major version: TEST_PG_CLIENT is a command prefix that runs them elsewhere, such as
"docker exec -i <container>" for the server's own tools (CI does this). Without it the installed tools are
used, and the tests are skipped when their version does not match the server's."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]
BASE_URL = os.environ.get("TEST_DATABASE_URL", "")
CLIENT = os.environ.get("TEST_PG_CLIENT", "").strip()


def _skip_reason() -> str | None:
    """Why the PostgreSQL tests cannot run here, or None when they can."""
    if not BASE_URL.startswith("postgresql"):
        return "needs a PostgreSQL TEST_DATABASE_URL"
    if CLIENT:
        return None
    if not shutil.which("pg_dump") or not shutil.which("pg_restore"):
        return "needs the PostgreSQL client tools, or TEST_PG_CLIENT"
    version = subprocess.run(["pg_dump", "--version"], capture_output=True, text=True, check=False)  # noqa: S607
    found = re.search(r"(\d+)", version.stdout)
    engine = create_engine(BASE_URL)
    try:
        with engine.connect() as conn:
            server = int(conn.scalar(text("SHOW server_version_num"))) // 10000
    finally:
        engine.dispose()
    if found and int(found.group(1)) != server:
        return f"pg_dump {found.group(1)} does not match the PostgreSQL {server} server; set TEST_PG_CLIENT"
    return None


SKIP = _skip_reason()
pytestmark = pytest.mark.skipif(SKIP is not None, reason=SKIP or "")


def _url(database: str) -> str:
    return make_url(BASE_URL).set(database=database).render_as_string(hide_password=False)


def _libpq(database: str) -> str:
    """The same database as a libpq connection string, for pg_dump and pg_restore."""
    return _url(database).replace("postgresql+psycopg://", "postgresql://")


def _pg(tool: str, database: str) -> str:
    """The command line the scripts run for pg_dump or pg_restore against this database (split on spaces)."""
    return " ".join([*shlex.split(CLIENT), tool, f"--dbname={_libpq(database)}"])


def _flask(database: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "APP_ENV": "testing", "TEST_DATABASE_URL": _url(database)}
    env["DEMO_PASSWORD"] = "Backup-test-password-1"
    return subprocess.run(
        [sys.executable, "-m", "flask", "--app", "wsgi", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _script(name: str, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(ROOT / "scripts" / name), *args],
        cwd=ROOT,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )


def _row_counts(database: str) -> dict[str, int]:
    engine = create_engine(_url(database))
    try:
        with engine.connect() as conn:
            tables = conn.scalars(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
            ).all()
            return {t: conn.scalar(text(f'SELECT count(*) FROM "{t}"')) for t in tables}  # noqa: S608
    finally:
        engine.dispose()


@pytest.fixture
def databases():
    suffix = uuid.uuid4().hex[:8]
    names = (f"backup_src_{suffix}", f"backup_dst_{suffix}")
    admin = create_engine(BASE_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        for name in names:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    yield names
    with admin.connect() as conn:
        for name in names:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


def test_backup_restores_into_an_empty_database(tmp_path, databases):
    source, target = databases
    assert _flask(source, "db", "upgrade").returncode == 0
    seeded = _flask(source, "seed-demo-users")
    assert seeded.returncode == 0, seeded.stderr

    store = tmp_path / "data" / "storage" / "inputs" / "ab"
    store.mkdir(parents=True)
    (store / "ab12.xlsx").write_bytes(b"stored input file")

    backups = tmp_path / "backups"
    old = backups / "20000101-000000"
    old.mkdir(parents=True)
    a_month_ago = time.time() - 40 * 86400
    os.utime(old, (a_month_ago, a_month_ago))

    made = _script(
        "backup.sh",
        str(backups),
        env={
            "PG_DUMP": _pg("pg_dump", source),
            "FILES_TAR": f"tar -czf - -C {tmp_path / 'data'} storage",
            "BACKUP_KEEP_DAYS": "30",
        },
    )
    assert made.returncode == 0, made.stderr
    folders = [p for p in backups.iterdir() if p.is_dir()]
    assert len(folders) == 1 and folders[0] != old  # the old backup is gone, the new one is complete
    backup = folders[0]
    assert {p.name for p in backup.iterdir()} == {"database.dump", "files.tar.gz", "SHA256SUMS"}

    restored_files = tmp_path / "restored"
    restored_files.mkdir()
    restore_env = {
        "PG_RESTORE": _pg("pg_restore", target),
        "FILES_UNTAR": f"tar -xzf - -C {restored_files}",
    }
    done = _script("restore.sh", str(backup), env=restore_env)
    assert done.returncode == 0, done.stderr

    checked = _flask(target, "db", "check")
    assert checked.returncode == 0, checked.stderr  # the restored schema matches the migrations
    counts = _row_counts(target)
    assert counts == _row_counts(source)
    assert counts["user_account"] == 4
    restored = restored_files / "storage" / "inputs" / "ab" / "ab12.xlsx"
    assert restored.read_bytes() == b"stored input file"

    again = _script("restore.sh", str(backup), env=restore_env)
    assert again.returncode != 0  # the database is no longer empty
    assert _row_counts(target) == counts  # and nothing was changed


def test_restore_refuses_a_backup_that_does_not_match_its_checksums(tmp_path):
    backup = tmp_path / "20261201-020000"
    backup.mkdir()
    (backup / "database.dump").write_bytes(b"dump")
    (backup / "files.tar.gz").write_bytes(b"files")
    subprocess.run(
        ["sha256sum", "database.dump", "files.tar.gz"],  # noqa: S607
        cwd=backup,
        stdout=(backup / "SHA256SUMS").open("w"),
        check=True,
    )
    (backup / "files.tar.gz").write_bytes(b"changed afterwards")
    done = _script("restore.sh", str(backup), env={"PG_RESTORE": "false", "FILES_UNTAR": "false"})
    assert done.returncode != 0
    assert "Database restored" not in done.stdout
