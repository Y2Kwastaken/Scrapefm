"""Schema, migrations and constraints."""

from datetime import datetime, timezone

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from lastfm_scraper.db import Artist, Base, Scrobble, Track, User, make_engine, make_session_factory
from lastfm_scraper.db.migrate import downgrade, upgrade


@pytest.fixture
def migrated(tmp_path):
    eng = make_engine(f"sqlite:///{tmp_path / 'm.db'}")
    upgrade(eng)
    yield eng
    eng.dispose()


def test_migrations_match_models(migrated):
    with migrated.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    assert diff == []


def test_migrations_downgrade_cleanly(migrated):
    downgrade(migrated, "base")
    assert set(inspect(migrated).get_table_names()) <= {"alembic_version"}
    upgrade(migrated)
    assert "scrobbles" in inspect(migrated).get_table_names()


def test_unique_artist_key(session_factory):
    with session_factory() as s:
        s.add_all([Artist(name="Björk", name_key="björk"), Artist(name="BJÖRK", name_key="björk")])
        with pytest.raises(IntegrityError):
            s.flush()


def test_foreign_keys_are_enforced(session_factory):
    with session_factory() as s:
        s.add(Scrobble(user_id=999, track_id=999, played_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
        with pytest.raises(IntegrityError):
            s.flush()


def test_scrobble_identity_constraint(session_factory):
    t = datetime(2020, 1, 1, 12, 0, tzinfo=timezone.utc)
    with session_factory() as s:
        u = User(username="x", username_key="x")
        a = Artist(name="A", name_key="a")
        s.add_all([u, a])
        s.flush()
        tr = Track(artist_id=a.id, name="T", name_key="t")
        s.add(tr)
        s.flush()
        s.add(Scrobble(user_id=u.id, track_id=tr.id, played_at=t, seq=0))
        s.add(Scrobble(user_id=u.id, track_id=tr.id, played_at=t, seq=1))   # a genuine repeat is fine
        s.flush()
        s.add(Scrobble(user_id=u.id, track_id=tr.id, played_at=t, seq=1))
        with pytest.raises(IntegrityError):
            s.flush()


def test_datetimes_round_trip_as_utc(session_factory):
    with session_factory() as s:
        u = User(username="x", username_key="x",
                 last_collected_at=datetime(2020, 6, 1, 7, 0, tzinfo=timezone.utc))
        s.add(u)
        s.commit()
        uid = u.id
    with session_factory() as s:
        assert s.get(User, uid).last_collected_at == datetime(2020, 6, 1, 7, 0, tzinfo=timezone.utc)
        assert s.get(User, uid).last_collected_at.tzinfo is not None


def test_naive_datetimes_are_rejected(session_factory):
    with session_factory() as s:
        s.add(User(username="x", username_key="x", last_collected_at=datetime(2020, 1, 1)))
        with pytest.raises(Exception, match="naive"):
            s.flush()


def test_session_factory_works_on_fresh_file(tmp_path):
    eng = make_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    Base.metadata.create_all(eng)
    with make_session_factory(eng)() as s:
        assert s.query(User).count() == 0
    eng.dispose()


def test_upgrade_from_first_revision_preserves_data(tmp_path):
    from sqlalchemy import text

    eng = make_engine(f"sqlite:///{tmp_path / 'old.db'}")
    upgrade(eng, "0001")
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, username_key, created_at, updated_at) "
                          "VALUES (1, 'u', 'u', '2024-01-01', '2024-01-01')"))
        conn.execute(text("INSERT INTO artists (id, name, name_key, created_at, updated_at) "
                          "VALUES (1, 'A', 'a', '2024-01-01', '2024-01-01')"))
        conn.execute(text("INSERT INTO tracks (id, artist_id, name, name_key, created_at, updated_at) "
                          "VALUES (1, 1, 'T', 't', '2024-01-01', '2024-01-01')"))
        conn.execute(text("INSERT INTO scrobbles (user_id, track_id, played_at, seq, created_at) "
                          "VALUES (1, 1, '2024-01-01 10:00:00', 0, '2024-01-01')"))
    upgrade(eng)
    with eng.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0003"
        assert conn.execute(text("SELECT count(*) FROM scrobbles")).scalar() == 1
        assert conn.execute(text("SELECT scrobbles_synced_through FROM users")).scalar() is None
    eng.dispose()
