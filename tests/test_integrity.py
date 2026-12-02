"""Data-integrity audit: same-minute repeats, page boundaries, list changes while paging,
gaps between runs, plays outside the expected years, and timezone fallbacks."""

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from lastfm_scraper.collector import CallableFetcher, Collector
from lastfm_scraper.db import CollectionEvent, CollectionRun, Scrobble, User
from lastfm_scraper.ingest import Ingestor
from lastfm_scraper.scraper.parsers import ChartRow
from tests.fake_site import FakeSite, FakeUser, Play

T0 = datetime(2024, 6, 1, 12, 30, tzinfo=timezone.utc)


def row(track="Song", at=T0):
    return ChartRow(kind="track", name=track, artist="A", url=f"https://www.last.fm/music/A/_/{track}", timestamp=at)


def count(s, *where):
    return s.scalar(select(func.count(Scrobble.id)).where(*where))


def events(s, kind):
    return list(s.scalars(select(CollectionEvent).where(CollectionEvent.kind == kind)))


def run(session_factory, site, settings, mode="full", steps=("profile", "scrobbles")):
    c = Collector(session_factory, CallableFetcher(site.fetch), settings)
    run_id = c.create_run("bob", mode, list(steps))
    return run_id, c.run(run_id)


def user_with(plays, since=date(2024, 1, 1)) -> FakeUser:
    return FakeUser("bob", since=since, plays=plays)


def spaced(n, start=T0, step=timedelta(minutes=5), track="T"):
    return [Play("A", f"{track}{i}", start - i * step) for i in range(n)]


# --------------------------------------------------------------------------- ingestion unit level

def test_carry_keeps_repeat_split_by_page_boundary(session_factory):
    with session_factory() as s:
        ing = Ingestor(s)
        u = ing.get_or_create_user("u")
        p1 = ing.ingest_scrobbles(u, [row("Other", T0 + timedelta(minutes=2)), row()])
        assert p1.tail and list(p1.tail.values()) == [1]
        # page 2 starts with the second play of the same minute
        p2 = ing.ingest_scrobbles(u, [row(), row("Older", T0 - timedelta(hours=1))], carry=p1.tail)
        assert p2.inserted == 2
        assert count(s) == 4


def test_without_carry_boundary_repeat_is_treated_as_shift(session_factory):
    with session_factory() as s:
        ing = Ingestor(s)
        u = ing.get_or_create_user("u")
        ing.ingest_scrobbles(u, [row()])
        assert ing.ingest_scrobbles(u, [row()]).inserted == 0     # conservative: same play seen twice


def test_group_spanning_three_pages(session_factory):
    with session_factory() as s:
        ing = Ingestor(s)
        u = ing.get_or_create_user("u")
        a = ing.ingest_scrobbles(u, [row("X", T0 + timedelta(minutes=1)), row(), row()])
        b = ing.ingest_scrobbles(u, [row(), row(), row()], carry=a.tail)
        c = ing.ingest_scrobbles(u, [row(), row("Y", T0 - timedelta(minutes=9))], carry=b.tail)
        assert (a.inserted, b.inserted, c.inserted) == (3, 3, 2)
        assert count(s, Scrobble.played_at == T0) == 6
        # re-running every page with carries changes nothing
        a2 = ing.ingest_scrobbles(u, [row("X", T0 + timedelta(minutes=1)), row(), row()])
        b2 = ing.ingest_scrobbles(u, [row(), row(), row()], carry=a2.tail)
        c2 = ing.ingest_scrobbles(u, [row(), row("Y", T0 - timedelta(minutes=9))], carry=b2.tail)
        assert a2.inserted + b2.inserted + c2.inserted == 0


# --------------------------------------------------------------------------- full collection

def test_repeat_listens_across_page_boundaries_are_kept(session_factory, settings):
    # 5 rows per page; the same track twice in one minute lands on rows 5 and 6.
    plays = spaced(4, T0 + timedelta(hours=1)) + [Play("A", "Loop", T0), Play("A", "Loop", T0 + timedelta(seconds=40))]
    plays += spaced(4, T0 - timedelta(hours=1), track="Old")
    site = FakeSite(user_with(plays), page_size=5)
    _, status = run(session_factory, site, settings, steps=["scrobbles"])
    assert status == "completed"
    with session_factory() as s:
        assert count(s) == 10
        assert count(s, Scrobble.played_at == T0) == 2


def test_list_growing_while_paging_does_not_create_false_repeats(session_factory, settings):
    plays = spaced(12, datetime(2024, 6, 1, 12, 0, tzinfo=timezone.utc), timedelta(minutes=30))
    site = FakeSite(user_with(plays), page_size=5)
    newest = max(p.at for p in plays)

    def new_play(site):        # between pages 1 and 2 of the 2024 window: 1 new play pushes rows down
        site.users["bob"].plays.append(Play("A", "Brand new", newest + timedelta(minutes=10)))

    site.before_url["from=2024-01-01&to=2024-12-31&page=2"] = new_play
    _, status = run(session_factory, site, settings, steps=["profile", "scrobbles"])
    assert status == "completed"
    with session_factory() as s:
        assert count(s) == 12                    # the shifted boundary row was not stored twice
        assert events(s, "list_grew")
    # The new play sits above the pages already read; the next incremental run picks it up.
    _, status = run(session_factory, site, settings, mode="incremental", steps=["scrobbles"])
    assert status == "completed"
    with session_factory() as s:
        assert count(s) == 13


def test_deleted_scrobble_while_paging_triggers_rescan_without_gap(session_factory, settings):
    plays = spaced(12, datetime(2024, 6, 1, 12, 0, tzinfo=timezone.utc), timedelta(minutes=30))
    site = FakeSite(user_with(plays), page_size=5)

    def delete_newest(site):   # a deletion pulls every later row up one place: one would be skipped
        bob = site.users["bob"]
        bob.plays.remove(max(bob.plays, key=lambda p: p.at))

    site.before_url["from=2024-01-01&to=2024-12-31&page=2"] = delete_newest
    _, status = run(session_factory, site, settings, steps=["profile", "scrobbles"])
    assert status == "completed"
    with session_factory() as s:
        # all 11 surviving plays are stored (the deleted one was stored before it disappeared)
        assert count(s) == 12
        assert events(s, "list_shrank")


def test_plays_before_scrobbling_since_are_collected(session_factory, settings):
    plays = spaced(3) + [Play("A", "Imported", datetime(2009, 5, 5, 10, 0, tzinfo=timezone.utc))]
    site = FakeSite(user_with(plays, since=date(2023, 3, 1)), page_size=5)
    _, status = run(session_factory, site, settings)
    assert status == "completed"
    with session_factory() as s:
        assert count(s) == 4
    assert any("from=2002-01-01&to=2022-12-31" in u for u in site.requests)


def test_every_page_of_every_year_is_requested(session_factory, settings):
    plays = []
    for year, n in ((2024, 12), (2023, 7), (2021, 3)):
        plays += spaced(n, datetime(year, 6, 1, tzinfo=timezone.utc), timedelta(hours=3), track=f"y{year}-")
    site = FakeSite(user_with(plays, since=date(2021, 1, 1)), page_size=5)
    _, status = run(session_factory, site, settings, steps=["scrobbles"])
    assert status == "completed"
    with session_factory() as s:
        assert count(s) == 22
    pages = [u.split("library?")[1] for u in site.requests if "library?" in u]
    for year, n in ((2024, 12), (2023, 7), (2021, 3)):
        got = [p for p in pages if f"from={year}-01-01" in p]
        assert len(got) == -(-n // 5), (year, got)
    assert any("from=2022-01-01" in p for p in pages)        # empty year still checked


def test_empty_page_mid_window_fails_instead_of_skipping(session_factory, settings):
    plays = spaced(12, datetime(2024, 6, 1, tzinfo=timezone.utc), timedelta(hours=1))
    site = FakeSite(user_with(plays), page_size=5)
    this_year = datetime.now(timezone.utc).year
    site.empty_at.add(this_year - 2024 + 2)   # page 2 of the 2024 window (one empty page per later year)
    run_id, status = run(session_factory, site, settings, steps=["scrobbles"])
    assert status == "failed"
    with session_factory() as s:
        assert "CollectionAnomaly" in s.get(CollectionRun, run_id).error
    # resuming re-fetches that page and completes with nothing missing
    assert Collector(session_factory, CallableFetcher(site.fetch), settings).run(run_id) == "completed"
    with session_factory() as s:
        assert count(s) == 12


def test_unreadable_rows_are_reported_not_silent(session_factory, settings):
    plays = spaced(7, datetime(2024, 6, 1, tzinfo=timezone.utc), timedelta(hours=1))
    site = FakeSite(user_with(plays), page_size=5)
    site.hidden_rows.add(("A", "T3"))            # a row the parser can't read
    _, status = run(session_factory, site, settings, steps=["scrobbles"])
    assert status == "completed"
    with session_factory() as s:
        assert count(s) == 6
        incomplete = events(s, "window_incomplete")
        assert len(incomplete) == 2              # first pass -> rescan -> still missing -> reported
        assert incomplete[-1].data["missing"] == 1 and incomplete[-1].level == "warning"


# --------------------------------------------------------------------------- gaps between runs

def test_fresh_incremental_after_unfinished_one_leaves_no_gap(session_factory, settings):
    plays = spaced(6, datetime(2024, 6, 1, tzinfo=timezone.utc), timedelta(hours=1))
    site = FakeSite(user_with(plays), page_size=5)
    run(session_factory, site, settings)                      # full sync: watermark = newest play
    bob = site.users["bob"]
    newest = max(p.at for p in bob.plays)
    bob.plays += [Play("A", f"N{i}", newest + timedelta(hours=i + 1)) for i in range(12)]
    # incremental run pauses (CAPTCHA) after storing only the newest page
    site.challenge_at[len(site.requests) + 2] = "captcha"
    _, status = run(session_factory, site, settings, mode="incremental", steps=["scrobbles"])
    assert status == "paused"
    # a *new* incremental run (not a resume) must still read down to the last completed sync
    c = Collector(session_factory, CallableFetcher(site.fetch), settings)
    rid = c.create_run("bob", "incremental", ["scrobbles"])
    assert c.run(rid) == "completed"
    with session_factory() as s:
        assert count(s) == 18
        user = s.scalar(select(User))
        assert user.scrobbles_synced_through == max(p.at for p in bob.plays).replace(second=0)


def test_coverage_event_compares_with_profile_total(session_factory, settings):
    site = FakeSite(user_with(spaced(4)), page_size=5)
    run(session_factory, site, settings)
    with session_factory() as s:
        ev = events(s, "coverage")[-1]
        assert ev.data == {"stored": 4, "site_total": 4} and ev.level == "info"


# --------------------------------------------------------------------------- timezones

def test_missing_timezone_footer_falls_back_to_user_timezone(session_factory, settings):
    play = Play("A", "Late", datetime(2024, 6, 2, 3, 15, tzinfo=timezone.utc))   # 22:15 on Jun 1 in Chicago
    site = FakeSite(user_with([play]), page_size=5)
    run(session_factory, site, settings, steps=["profile"])            # learns the user's timezone
    site.timezone_footer = False
    run(session_factory, site, settings, steps=["scrobbles"])
    with session_factory() as s:
        assert count(s) == 1                                          # not a second, shifted copy
        assert s.scalar(select(Scrobble.played_at)) == play.at


@pytest.mark.parametrize("tzname", ["America/Chicago", "Asia/Kolkata", "Pacific/Auckland"])
def test_dst_and_offset_timezones_round_trip(session_factory, settings, tzname):
    # A play just after local midnight on a DST-change day, in different offsets.
    plays = [Play("A", "Edge", datetime(2024, 3, 10, 8, 1, tzinfo=timezone.utc)),
             Play("A", "Edge2", datetime(2024, 11, 3, 6, 59, tzinfo=timezone.utc))]
    u = user_with(plays)
    u.tz = tzname
    site = FakeSite(u, page_size=5)
    run(session_factory, site, settings)
    with session_factory() as s:
        assert sorted(s.scalars(select(Scrobble.played_at))) == sorted(p.at for p in plays)


def test_missing_window_total_is_reported(session_factory, settings, monkeypatch):
    import lastfm_scraper.collector.collector as coll
    from lastfm_scraper.scraper.parsers import parse_library

    def no_total(html, **kw):
        page = parse_library(html, **kw)
        page.total = None
        return page

    monkeypatch.setattr(coll, "parse_library", no_total)
    site = FakeSite(user_with(spaced(3)), page_size=5)
    _, status = run(session_factory, site, settings, steps=["scrobbles"])
    assert status == "completed"
    with session_factory() as s:
        assert events(s, "window_unverified")
