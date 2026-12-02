"""Normalization and history-preserving ingestion."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from lastfm_scraper.db import Album, Artist, ChartEntry, ListeningReport, LovedTrack, Scrobble, UserTag
from lastfm_scraper.ingest import Ingestor, name_key
from lastfm_scraper.scraper.parsers import (
    ChartRow,
    parse_library,
    parse_listening_report,
    parse_loved,
    parse_profile,
    parse_top_tracks,
)
from lastfm_scraper.scraper.parsers.tags import UserTag as ParsedTag

T0 = datetime(2024, 3, 1, 12, 0, tzinfo=timezone.utc)


def row(track="Song", artist="Artist", at=T0, album=None, album_url=None, exact=False):
    return ChartRow(kind="track", name=track, artist=artist, url=f"https://www.last.fm/music/{artist}/_/{track}",
                    album=album, album_url=album_url, timestamp=at, timestamp_exact=exact)


def count(s, model, *where):
    return s.scalar(select(func.count()).select_from(model).where(*where))


def test_name_key_normalizes_case_width_and_spaces():
    assert name_key("  The   Beatles ") == name_key("the beatles")
    assert name_key("ＡＢＣ") == name_key("abc")   # full-width
    assert name_key("Björk") != name_key("Bjork")  # accents are meaningful


def test_real_pages_are_idempotent(session_factory, fixture_html):
    with session_factory() as s:
        ing = Ingestor(s)
        user, r = ing.ingest_profile(parse_profile(fixture_html("emc298", "profile")))
        assert r.inserted == 10
        r1 = ing.ingest_scrobbles(user, parse_library(fixture_html("emc298", "library")).rows)
        assert (r1.inserted, r1.existing) == (40, 10)       # profile's 10 recent plays are the same plays
        r2 = ing.ingest_scrobbles(user, parse_library(fixture_html("emc298", "library_page2")).rows)
        assert r2.inserted == 50
        again = ing.ingest_scrobbles(user, parse_library(fixture_html("emc298", "library")).rows)
        assert again.inserted == 0
        assert ing.scrobble_count(user) == 100
        # exact seconds from the profile are kept on the minute-precision rows
        assert count(s, Scrobble, Scrobble.played_at_exact.isnot(None)) == 10


def test_same_minute_repeats_are_kept_but_page_overlap_is_not(session_factory):
    with session_factory() as s:
        ing = Ingestor(s)
        u = ing.get_or_create_user("u")
        # The same track twice in one minute (a genuine repeat) on page 1.
        assert ing.ingest_scrobbles(u, [row(at=T0), row(at=T0), row(track="Other", at=T0 - timedelta(minutes=3))]).inserted == 3
        # The list shifted: page 2 starts with page 1's last row again -> not a new play.
        assert ing.ingest_scrobbles(u, [row(track="Other", at=T0 - timedelta(minutes=3)),
                                        row(track="Older", at=T0 - timedelta(hours=1))]).inserted == 1
        # A later page showing three plays of that minute means a third one exists.
        assert ing.ingest_scrobbles(u, [row(at=T0)] * 3).inserted == 1
        seqs = sorted(s.scalars(select(Scrobble.seq).join(Scrobble.track).where(Scrobble.played_at == T0)))
        assert seqs == [0, 1, 2]


def test_now_playing_and_untimed_rows_are_skipped(session_factory):
    with session_factory() as s:
        ing = Ingestor(s)
        u = ing.get_or_create_user("u")
        np = row()
        np.now_playing = True
        r = ing.ingest_scrobbles(u, [np, row(at=None)])
        assert (r.inserted, r.skipped) == (0, 2)


def test_album_belongs_to_artist_in_its_url(session_factory, fixture_html):
    with session_factory() as s:
        ing = Ingestor(s)
        u = ing.get_or_create_user("emc298")
        snap = ing.begin_chart(u, "tracks", "ALL")
        ing.add_chart_page(snap, parse_top_tracks(fixture_html("emc298", "top_tracks")))
        entry = s.scalar(select(ChartEntry).where(ChartEntry.snapshot_id == snap.id, ChartEntry.rank == 1))
        assert entry.artist.name == "Billy Joe & the Checkmates"
        assert entry.album.artist.name == "Various Artists"
        assert entry.track.artist_id == entry.artist_id


def test_catalog_deduplicates_case_variants(session_factory):
    with session_factory() as s:
        ing = Ingestor(s)
        u = ing.get_or_create_user("u")
        ing.ingest_scrobbles(u, [row(artist="the smiths", at=T0), row(artist="The Smiths", at=T0 + timedelta(minutes=5))])
        assert count(s, Artist) == 1


def test_loved_history_survives_unlove_and_relove(session_factory, fixture_html):
    with session_factory() as s:
        ing = Ingestor(s)
        u = ing.get_or_create_user("Y2K_Ends")
        rows = parse_loved(fixture_html("Y2K_Ends", "loved")).rows
        first = ing.ingest_loved(u, rows)
        assert first.inserted == 14 and ing.finalize_loved(u, first.ids) == 0
        # Next scan: the first track was unloved.
        second = ing.ingest_loved(u, rows[1:])
        assert ing.finalize_loved(u, second.ids) == 1
        assert count(s, LovedTrack, LovedTrack.removed_at.isnot(None)) == 1
        # Loved again later: a new love event, the old one stays as history.
        relove = rows[0]
        relove.timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        third = ing.ingest_loved(u, [relove, *rows[1:]])
        ing.finalize_loved(u, third.ids)
        assert count(s, LovedTrack) == 15
        assert count(s, LovedTrack, LovedTrack.removed_at.is_(None)) == 14


def test_reports_upsert_per_period(session_factory, fixture_html):
    with session_factory() as s:
        ing = Ingestor(s)
        u = ing.get_or_create_user("Y2K_Ends")
        rep = parse_listening_report(fixture_html("Y2K_Ends", "listening_report_week"))
        a = ing.ingest_report(u, rep)
        b = ing.ingest_report(u, rep)
        assert a.id == b.id and count(s, ListeningReport) == 1
        assert a.data["top_artists"]["items"]   # full parsed report kept as JSON
        assert a.scrobbles == 356


def test_tags_are_soft_removed(session_factory):
    with session_factory() as s:
        ing = Ingestor(s)
        u = ing.get_or_create_user("u")
        r = ing.ingest_tags(u, [ParsedTag("rock", count=3), ParsedTag("Jazz", count=1)])
        ing.finalize_tags(u, r.ids)
        r = ing.ingest_tags(u, [ParsedTag("ROCK", count=4)])
        assert ing.finalize_tags(u, r.ids) == 1
        rock = s.scalar(select(UserTag).where(UserTag.removed_at.is_(None)))
        assert rock.tag.name == "rock" and rock.count == 4


def test_profile_snapshots_accumulate(session_factory, fixture_html):
    with session_factory() as s:
        ing = Ingestor(s)
        prof = parse_profile(fixture_html("emc298", "profile"))
        user, _ = ing.ingest_profile(prof)
        ing.ingest_profile(prof)
        s.refresh(user)
        assert len(user.snapshots) == 2
        assert user.total_scrobbles == 23850


def test_chart_ranks_are_unique_per_snapshot(session_factory, fixture_html):
    with session_factory() as s:
        ing = Ingestor(s)
        u = ing.get_or_create_user("emc298")
        page = parse_top_tracks(fixture_html("emc298", "top_tracks"))
        snap = ing.begin_chart(u, "tracks", "ALL")
        assert ing.add_chart_page(snap, page).inserted == 50
        assert ing.add_chart_page(snap, page).existing == 50   # re-adding a page after resume is harmless
        assert snap.total_items == 9590 and snap.total_pages == 192
        assert count(s, Album) > 0
