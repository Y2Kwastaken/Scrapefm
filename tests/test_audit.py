"""The data audit: clean collections pass; each kind of corruption is detected."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from lastfm_scraper.collector import CallableFetcher, Collector
from lastfm_scraper.db import Artist, ChartEntry, Scrobble, User, make_engine
from lastfm_scraper.db.audit import has_errors, run_audit
from lastfm_scraper.db.migrate import upgrade
from tests.fake_site import FakeSite, make_user


@pytest.fixture
def collected(engine, session_factory, settings):
    user = make_user("alice", n_plays=23)
    user.loved = [(p.artist, p.track, p.at + timedelta(minutes=1)) for p in user.plays[:3]]
    site = FakeSite(user, page_size=5)
    c = Collector(session_factory, CallableFetcher(site.fetch), settings)
    assert c.run(c.create_run("alice", "full")) == "completed"
    return engine, session_factory


def findings(engine, session_factory):
    with session_factory() as s:
        return {f.check: f for f in run_audit(engine, s)}


def test_clean_collection_passes(collected):
    result = findings(*collected)
    assert not has_errors(list(result.values()))
    assert all(f.severity == "ok" for f in result.values()), [f for f in result.values() if f.severity != "ok"]


def test_detects_non_minute_played_at(collected):
    engine, sf = collected
    with sf() as s:
        s.execute(update(Scrobble).where(Scrobble.id == 1).values(
            played_at=datetime(2024, 1, 1, 10, 0, 17, tzinfo=timezone.utc)))
        s.commit()
    assert findings(engine, sf)["scrobble_minute_precision"].count == 1


def test_detects_exact_time_outside_minute_and_seq_gap(collected):
    engine, sf = collected
    with sf() as s:
        sc = s.scalar(select(Scrobble).where(Scrobble.played_at_exact.isnot(None)))
        sc.played_at_exact = sc.played_at + timedelta(minutes=3)
        other = s.scalar(select(Scrobble).where(Scrobble.id != sc.id))
        other.seq = 2
        s.commit()
    f = findings(engine, sf)
    assert f["scrobble_exact_time_mismatch"].count == 1
    assert f["scrobble_seq_gaps"].count == 1 and f["scrobble_seq_gaps"].severity == "warning"


def test_detects_watermark_ahead_of_data_and_name_key_drift(collected):
    engine, sf = collected
    with sf() as s:
        s.scalar(select(User)).scrobbles_synced_through = datetime(2030, 1, 1, tzinfo=timezone.utc)
        s.scalar(select(Artist)).name_key = "something else"
        s.commit()
    f = findings(engine, sf)
    assert f["sync_watermark_ahead_of_data"].count == 1 and f["artists_name_key"].count == 1
    assert has_errors(list(f.values()))


def test_detects_chart_artist_mismatch(collected):
    engine, sf = collected
    with sf() as s:
        entry = s.scalar(select(ChartEntry).where(ChartEntry.track_id.isnot(None)))
        other_artist = s.scalar(select(Artist.id).where(Artist.id != entry.artist_id))
        entry.artist_id = other_artist
        s.commit()
    assert findings(engine, sf)["chart_track_artist_mismatch"].count == 1


def test_detects_foreign_key_violations(collected):
    engine, sf = collected
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text("UPDATE scrobbles SET track_id = 99999 WHERE id = 1"))
    assert findings(engine, sf)["foreign_keys"].count == 1


def test_check_constraints_exist_after_migration(tmp_path):
    eng = make_engine(f"sqlite:///{tmp_path / 'c.db'}")
    upgrade(eng)
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, username_key, created_at, updated_at) "
                          "VALUES (1, 'u', 'u', '2024-01-01', '2024-01-01')"))
    for stmt in (
        "INSERT INTO collection_runs (user_id, mode, status, steps, checkpoint, stats, pages_fetched, created_at, "
        "updated_at) VALUES (1, 'full', 'exploded', '[]', '{}', '{}', 0, '2024-01-01', '2024-01-01')",
        "INSERT INTO collection_runs (user_id, mode, status, steps, checkpoint, stats, pages_fetched, created_at, "
        "updated_at) VALUES (1, 'sideways', 'pending', '[]', '{}', '{}', 0, '2024-01-01', '2024-01-01')",
        "INSERT INTO collection_events (kind, level, message, at) VALUES ('x', 'loud', 'm', '2024-01-01')",
    ):
        with pytest.raises(IntegrityError), eng.begin() as conn:
            conn.execute(text(stmt))
    eng.dispose()
