"""Database backups and milestone notifications (Qt-free helpers, then the worker and bridge)."""

import sqlite3
from datetime import datetime, timedelta

import pytest
from sqlalchemy import update

from lastfm_scraper.db import User
from lastfm_scraper.desktop import backup, milestones, model
from tests.test_desktop_app import qapp  # noqa: F401
from tests.test_desktop_insights import TOKYO, Library, tokyo
from tests.test_desktop_tray import settings  # noqa: F401


# --------------------------------------------------------------------------- backup

def test_a_backup_is_a_full_copy_next_to_the_database(lib_db, settings):
    when = datetime(2026, 12, 3, 9, 30, 5)
    path = backup.backup(settings.database_url, now=when)
    db = backup.database_path(settings.database_url)
    assert path == db.parent / "backups" / f"{db.stem}-20261203-093005.db"
    with sqlite3.connect(path) as copy:
        assert copy.execute("select count(*) from scrobbles").fetchone()[0] == 3
    with pytest.raises(FileExistsError):                    # never overwrites
        backup.backup(settings.database_url, now=when)
    assert backup.backup_folder(settings.database_url) == path.parent


def test_only_sqlite_files_can_be_backed_up(tmp_path):
    for url in ("postgresql://u@h/db", "sqlite://", "sqlite:///:memory:"):
        with pytest.raises(ValueError):
            backup.backup(url)
        assert backup.backup_folder(url) is None
    with pytest.raises(FileNotFoundError):
        backup.backup(f"sqlite:///{tmp_path / 'missing.db'}")


@pytest.fixture
def lib_db(session_factory):
    lib = Library(session_factory)
    lib.play("A", "a", tokyo(2026, 11, 1, 12), n=3)
    return lib


# --------------------------------------------------------------------------- milestones

def test_total_crossed():
    assert milestones.total_crossed(189_990, 190_004) == 190_000
    assert milestones.total_crossed(185_000, 211_000) == 210_000      # the highest one passed
    assert milestones.total_crossed(190_000, 190_500) is None         # was already there
    assert milestones.total_crossed(None, 190_000) is None and milestones.total_crossed(5, None) is None
    assert milestones.total_crossed(0, 9_999) is None and milestones.total_crossed(9_999, 10_000) == 10_000


def test_streaks():
    assert milestones.streaks([]) == (0, 0)
    assert milestones.streaks([5]) == (1, 1)
    assert milestones.streaks([1, 2, 3, 7, 8]) == (2, 3)
    assert milestones.streaks([1, 2, 3, 4, 4, 6, 7, 8, 9, 10]) == (5, 5)


def test_the_watcher_notes_only_what_is_new(session_factory):
    lib = Library(session_factory, total=19_990)
    start = tokyo(2026, 11, 1, 12)
    for d in range(7):                                      # a 7-day streak exists at start: no note
        lib.play("A", "a", start + timedelta(days=d))
    w = milestones.Watcher()

    def check():
        with session_factory() as s:
            return w.check(s, model.users(s), TOKYO)

    assert check() == []
    lib.play("A", "a", start + timedelta(days=7))           # day 8 in a row: a new longest streak
    assert check() == [("New longest streak: 8 days", "alice has played music 8 days in a row, the longest yet.")]
    assert check() == []                                    # nothing moved
    lib.play("A", "a", start + timedelta(days=30))          # newest play moved, no new record
    with session_factory.begin() as s:
        s.execute(update(User).values(total_scrobbles=20_003))
    assert check() == [("20,000 scrobbles", "alice passed 20,000 scrobbles on Last.fm.")]


# --------------------------------------------------------------------------- worker and bridge

def test_the_worker_backs_up_and_the_bridge_shows_it(qapp, lib_db, session_factory, settings):
    from lastfm_scraper.desktop.bridge import Collection
    from lastfm_scraper.desktop.worker import BackendWorker

    worker = BackendWorker(settings, session_factory)
    col = Collection()
    col.attach(worker)
    col.backup()                                            # same thread here: answered at once
    assert col.backupState == "done" and col.backupError == ""
    assert col.backupPath.endswith(".db") and col.backupFolderUrl.endswith("/backups")
    worker.settings = settings.model_copy(update={"database_url": "postgresql://u@h/db"})
    col.backup()
    assert col.backupState == "failed" and col.backupError.startswith("ValueError")

