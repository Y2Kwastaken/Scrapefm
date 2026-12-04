"""Database backups from the desktop app (Qt-free): a consistent copy of the live SQLite file, made
with SQLite's online backup API from a read-only connection, so a collection may keep writing.
Backups are never deleted or overwritten here."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url

FOLDER = "backups"


def database_path(database_url: str) -> Path | None:
    """The SQLite file behind ``database_url``; None for another database or an in-memory one."""
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return None
    return Path(url.database).expanduser().resolve()


def backup_folder(database_url: str) -> Path | None:
    path = database_path(database_url)
    return path.parent / FOLDER if path is not None else None


def backup(database_url: str, now: datetime | None = None) -> Path:
    """Copy the database to ``<its folder>/backups/<name>-YYYYMMDD-HHMMSS.db`` and return the copy's
    path. Raises ``ValueError`` for a database that isn't a SQLite file, ``FileExistsError`` rather
    than overwrite, and ``sqlite3.Error`` if the copy fails (a partial copy is removed)."""
    source = database_path(database_url)
    if source is None:
        raise ValueError("only a SQLite database file can be backed up")
    if not source.is_file():
        raise FileNotFoundError(f"no database at {source}")
    folder = source.parent / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    target = folder / f"{source.stem}-{stamp}.db"
    if target.exists():
        raise FileExistsError(f"{target} exists already")
    src = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    finally:
        src.close()
    return target
