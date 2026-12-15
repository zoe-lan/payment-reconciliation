"""File storage.

Inputs are content-addressed: inputs/<first two hex digits>/<sha256><suffix>. The same file is stored once,
whatever its name, and input_file records its name, type and date. Files produced by the engine go to
outputs/<SD>/<engine run id>/. Stored names are generated, never taken from the user (no path tricks).
"""

from __future__ import annotations

import hashlib
import shutil
from datetime import date
from pathlib import Path

from flask import current_app
from sqlalchemy import select

from app.extensions import db
from app.models import FileType, InputFile, User

CHUNK = 1024 * 1024
# The file types the store keeps (the engine reads Excel and PDF). Stored and temporary names end in one of
# these constants, never in text taken from an uploaded file name.
SUFFIXES = (".xlsx", ".xlsm", ".xls", ".pdf")


def root() -> Path:
    return Path(current_app.config["STORAGE_DIR"])


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def safe_suffix(name: str) -> str:
    """The suffix of `name` when it is one of SUFFIXES (lower case), else ""."""
    wanted = Path(name).suffix.lower()
    for suffix in SUFFIXES:
        if wanted == suffix:
            return suffix
    return ""


def resolve(stored_path: str) -> Path:
    """Absolute path of a stored file; refuses paths that leave the storage folder."""
    base = root().resolve()
    path = (base / stored_path).resolve()
    if base not in path.parents:
        raise ValueError("Stored path is outside the storage folder.")
    return path


def store_input(
    source: Path,
    file_type: FileType,
    *,
    business_date: date | None = None,
    original_name: str | None = None,
    user: User | None = None,
) -> InputFile:
    """Copy a file into the store (once) and return its input_file record."""
    source = Path(source)
    sha = sha256_of(source)
    existing = db.session.scalars(select(InputFile).where(InputFile.sha256 == sha)).first()
    if existing is not None:
        return existing
    suffix = safe_suffix(source.name)
    relative = Path("inputs") / sha[:2] / f"{sha}{suffix}"
    target = root() / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        shutil.copyfile(source, target)
    record = InputFile(
        file_type=file_type.value,
        business_date=business_date,
        original_name=(original_name or source.name)[:255],
        stored_path=relative.as_posix(),
        sha256=sha,
        size_bytes=target.stat().st_size,
        uploaded_by_id=user.id if user is not None else None,
    )
    db.session.add(record)
    db.session.flush()
    return record


def output_dir(sd: date, engine_run_id: int) -> Path:
    return root() / "outputs" / sd.isoformat() / str(engine_run_id)


def save_output(sd: date, engine_run_id: int, source: Path) -> Path:
    folder = output_dir(sd, engine_run_id)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / Path(source).name
    shutil.copyfile(source, target)
    return target


def outputs(sd: date, engine_run_id: int) -> list[Path]:
    folder = output_dir(sd, engine_run_id)
    return sorted(p for p in folder.iterdir() if p.is_file()) if folder.exists() else []
