"""Desktop Overview data (Qt-free): queries on a fake-site database, image candidates and their
fallback order, and the image cache / downloader with a fake opener (never the network)."""

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update

from lastfm_scraper import __version__
from lastfm_scraper.api import services
from lastfm_scraper.collector import CallableFetcher, Collector
from lastfm_scraper.db import Album, Artist, User
from lastfm_scraper.desktop import images, overview
from tests.fake_site import FakeSite, FakeUser, Play

TOKYO = ZoneInfo("Asia/Tokyo")          # +9, no DST: local hours/days differ from UTC and from the profile's zone
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)     # Wed 2 Dec 21:00 in Tokyo
CDN = "https://lastfm-img.freetls.fastly.net/i/u"
H = {k: k * 32 for k in "abcdef"}       # fake image hashes
BLANK_ARTIST, BLANK_ALBUM = "2a96cbd8b46e442fc41c2b86b821562f", "c6f59c1e5e7240a4c0d427abd71f3dbb"


def plays(artist, track, album, first, n, album_artist=None):
    return [Play(artist, track, first + timedelta(minutes=i), album=album, album_artist=album_artist)
            for i in range(n)]


def listening():
    utc = timezone.utc
    return (plays("Radiohead", "Creep", "Pablo Honey", datetime(2026, 12, 1, 13, 0, tzinfo=utc), 6)   # Tokyo 1 Dec 22:00
            + plays("Björk", "Jóga", "Homogenic", datetime(2026, 11, 29, 1, 0, tzinfo=utc), 3)        # Tokyo 29 Nov 10:00
            + plays("The Smiths", "This Charming Man", "Hatful of Hollow",
                    datetime(2026, 11, 10, 20, 0, tzinfo=utc), 4)                                     # Tokyo 11 Nov 05:00
            + plays("Lykke Li", "I Follow Rivers", "Indie Hits", datetime(2026, 3, 15, 3, 0, tzinfo=utc), 2,
                    album_artist="Various Artists")                                                   # Tokyo 15 Mar 12:00
            + plays("Lykke Li", "Little Bit", "Youth Novels", datetime(2024, 6, 1, 8, 0, tzinfo=utc), 10))  # Tokyo 17:00


@pytest.fixture
def collected(session_factory, settings):
    """alice's 25 plays collected through the fake site, with image URLs set for the fallback tests."""
    site = FakeSite(FakeUser("alice", plays=listening()), page_size=10)
    c = Collector(session_factory, CallableFetcher(site.fetch), settings)
    assert c.run(c.create_run("alice", "full")) == "completed"
    images_by_artist = {"Radiohead": f"{CDN}/avatar70s/{H['a']}.jpg", "Björk": f"{CDN}/avatar70s/{BLANK_ARTIST}.png",
                        "The Smiths": None, "Lykke Li": None}
    covers = {"Pablo Honey": f"{CDN}/64s/{H['b']}.jpg", "Homogenic": f"{CDN}/64s/{H['c']}.jpg",
              "Hatful of Hollow": f"http://lastfm-img.freetls.fastly.net/i/u/64s/{H['d']}.jpg",     # not https
              "Indie Hits": f"{CDN}/64s/{H['e']}.jpg", "Youth Novels": f"{CDN}/64s/{BLANK_ALBUM}.jpg"}
    with session_factory.begin() as s:
        for name, url in images_by_artist.items():
            s.execute(update(Artist).where(Artist.name == name).values(image_url=url))
        for name, url in covers.items():
            s.execute(update(Album).where(Album.name == name).values(image_url=url))
        s.execute(update(User).values(total_scrobbles=100))
    return session_factory


def big(h):
    return f"{CDN}/300x300/{h}.jpg"


def small(h, size="64s"):
    return f"{CDN}/{size}/{h}.jpg"


def data(session_factory, range_key="all", bucket=""):
    with session_factory() as s:
        return overview.overview(s, "alice", range_key, bucket, tz=TOKYO, now=NOW)


# --------------------------------------------------------------------------- queries

def test_tiles_hero_and_top_lists_for_all_stored(collected):
    d = data(collected)
    assert (d["profile"], d["stored"], d["total"]) == ("alice", 25, 100)
    t = d["tiles"]
    assert (t["scrobbles"], t["artists"], t["albums"], t["tracks"]) == (25, 4, 5, 5)
    assert t["coverage"] == 25.0
    first, last = datetime(2024, 6, 1, 8, 0, tzinfo=timezone.utc), datetime(2026, 12, 1, 13, 5, tzinfo=timezone.utc)
    assert t["dailyAverage"] == round(25 / (last + timedelta(minutes=1) - first).days, 2)
    assert [(a["rank"], a["name"], a["plays"]) for a in d["artists"]] == [
        (1, "Lykke Li", 12), (2, "Radiohead", 6), (3, "The Smiths", 4), (4, "Björk", 3)]
    assert d["artists"][1]["fraction"] == 0.5
    assert [(r["name"], r["artist"], r["plays"]) for r in d["tracks"]] == [
        ("Little Bit", "Lykke Li", 10), ("Creep", "Radiohead", 6), ("This Charming Man", "The Smiths", 4),
        ("Jóga", "Björk", 3), ("I Follow Rivers", "Lykke Li", 2)]
    hero = d["hero"]
    assert (hero["name"], hero["plays"], hero["share"]) == ("Lykke Li", 12, 48.0)
    assert (hero["track"], hero["trackPlays"]) == ("Little Bit", 10)


@pytest.mark.parametrize("range_key, scrobbles, top, share, bucket, points", [
    ("7d", 9, "Radiohead", 600 / 9, "day", 7),          # 26 Nov .. 2 Dec (Tokyo)
    ("30d", 13, "Radiohead", 600 / 13, "day", 30),      # 3 Nov .. 2 Dec
    ("12m", 15, "Radiohead", 40.0, "week", 53),         # 3 Dec 2025 .. 2 Dec 2026, Monday weeks
    ("all", 25, "Lykke Li", 48.0, "month", 31),         # Jun 2024 .. Dec 2026
])
def test_range_filter(collected, range_key, scrobbles, top, share, bucket, points):
    d = data(collected, range_key)
    assert d["tiles"]["scrobbles"] == scrobbles and sum(d["hours"]) == scrobbles
    assert d["hero"]["name"] == top and d["hero"]["share"] == pytest.approx(share)
    assert d["bucket"] == bucket and len(d["timeline"]) == points
    assert sum(p["count"] for p in d["timeline"]) == scrobbles
    assert d["stored"] == 25                        # the coverage tile is about the whole profile


def test_last_n_days_are_local_calendar_days(collected):
    rng = overview.date_range("7d", TOKYO, NOW)
    assert rng.start == datetime(2026, 11, 26, tzinfo=TOKYO) and rng.end == datetime(2026, 12, 3, tzinfo=TOKYO)
    assert data(collected, "7d")["tiles"]["dailyAverage"] == round(9 / 7, 2)
    with pytest.raises(ValueError):
        overview.date_range("5y", TOKYO, NOW)


def test_timeline_buckets(collected):
    def series(range_key, bucket):
        return [(datetime.fromtimestamp(p["t"] / 1000, TOKYO).strftime("%Y-%m-%d"), p["count"])
                for p in data(collected, range_key, bucket)["timeline"]]

    assert series("7d", "day") == [("2026-11-26", 0), ("2026-11-27", 0), ("2026-11-28", 0), ("2026-11-29", 3),
                                   ("2026-11-30", 0), ("2026-12-01", 6), ("2026-12-02", 0)]
    assert series("7d", "week") == [("2026-11-23", 3), ("2026-11-30", 6)]          # weeks start on Monday
    assert series("all", "year") == [("2024-01-01", 10), ("2025-01-01", 0), ("2026-01-01", 15)]
    months = dict(series("all", "month"))
    assert len(months) == 31 and months["2024-06-01"] == 10 and months["2026-03-01"] == 2
    assert months["2026-11-01"] == 7 and months["2026-12-01"] == 6 and months["2025-06-01"] == 0


def test_rebucketing_matches_the_api_timeline(collected):
    """Week/month/year rolled up from local days equal the API's own bucketing in the same zone."""
    base = data(collected, "all", "day")
    with collected() as s:
        user = s.scalar(select(User))
        for bucket in overview.BUCKETS:
            api = {p["start"].timestamp() * 1000: p["scrobbles"]
                   for p in services.timeline(s, user, overview.date_range("all", TOKYO, NOW), bucket, TOKYO)["points"]}
            ours = {p["t"]: p["count"] for p in overview.rebucket(base, bucket)["timeline"] if p["count"]}
            assert ours == api, bucket


def test_hours_are_local_time(collected):
    hours = data(collected)["hours"]
    assert len(hours) == 24
    assert {h: n for h, n in enumerate(hours) if n} == {22: 6, 10: 3, 5: 4, 12: 2, 17: 10}
    with collected() as s:                           # the API keeps the profile's own zone (Chicago)
        api = services.hours(s, s.scalar(select(User)), overview.date_range("all", TOKYO, NOW))
    assert {h["hour"]: h["scrobbles"] for h in api if h["scrobbles"]} == {7: 6, 19: 3, 14: 4, 22: 2, 3: 10}


@pytest.mark.parametrize("days, bucket", [(1, "day"), (92, "day"), (93, "week"), (731, "week"), (732, "month"),
                                          (9000, "month")])
def test_default_bucket_by_span(days, bucket):
    assert overview.default_bucket(timedelta(days=days)) == bucket


def test_unknown_profile_and_empty_range(collected, session_factory):
    with collected() as s:
        assert overview.overview(s, "nobody", "all", tz=TOKYO, now=NOW) is None
        later = overview.overview(s, "ALICE", "7d", tz=TOKYO, now=NOW + timedelta(days=60))
    assert later["profile"] == "alice" and later["tiles"]["scrobbles"] == 0
    assert later["hero"] is None and later["artists"] == [] and later["tracks"] == []
    assert later["tiles"]["dailyAverage"] == 0 and later["hours"] == [0] * 24
    assert [p["count"] for p in later["timeline"]] == [0] * 7


def test_local_tz_follows_tz_and_etc_localtime(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert overview.local_tz() == ZoneInfo("Asia/Tokyo")
    monkeypatch.setenv("TZ", "Not/AZone")
    tz = overview.local_tz()            # /etc/localtime (or the current offset): DST-aware when it can be
    assert datetime(2026, 7, 1, tzinfo=tz).utcoffset() is not None


# --------------------------------------------------------------------------- image candidates (fallback order)

def test_artist_images_fall_back_to_their_most_played_album_cover(collected):
    d = data(collected)
    art = {a["name"]: a["candidates"] for a in d["artists"]}
    # Photo, then the album cover; each at 300x300, then at the stored size.
    assert art["Radiohead"] == [big(H["a"]), small(H["a"], "avatar70s"), big(H["b"]), small(H["b"])]
    assert art["Björk"] == [big(H["c"]), small(H["c"])]           # blank star photo skipped
    assert art["Lykke Li"] == [big(H["e"]), small(H["e"])]        # most-played album has the blank cover: next one
    assert art["The Smiths"] == []                               # http cover refused: monogram
    assert d["hero"]["candidates"] == art["Lykke Li"]
    tracks = {t["name"]: t["candidates"] for t in d["tracks"]}
    assert tracks == {"Little Bit": [], "Creep": [big(H["b"]), small(H["b"])], "This Charming Man": [],
                      "Jóga": [big(H["c"]), small(H["c"])], "I Follow Rivers": [big(H["e"]), small(H["e"])]}


def test_album_fallback_follows_the_range(collected):
    """Last 7 days: Lykke Li isn't played, Radiohead's photo still comes first."""
    d = data(collected, "7d")
    assert {a["name"]: a["candidates"][::2] for a in d["artists"]} == {"Radiohead": [big(H["a"]), big(H["b"])],
                                                                        "Björk": [big(H["c"])]}


# --------------------------------------------------------------------------- URL rules

@pytest.mark.parametrize("url, ok", [
    (f"{CDN}/64s/{H['a']}.jpg", True),
    (f"https://lastfm.freetls.fastly.net/i/u/300x300/{H['a']}.png", True),
    (f"https://lastfm-img.freetls.fastly.net/i/u/ar0/{H['a']}", True),
    (f"http://lastfm-img.freetls.fastly.net/i/u/64s/{H['a']}.jpg", False),           # not https
    (f"https://evil.example/i/u/64s/{H['a']}.jpg", False),                            # not the CDN
    (f"https://lastfm-img.freetls.fastly.net.evil.example/i/u/64s/{H['a']}.jpg", False),
    (f"https://user@lastfm-img.freetls.fastly.net/i/u/64s/{H['a']}.jpg", False),
    (f"https://lastfm-img.freetls.fastly.net:8443/i/u/64s/{H['a']}.jpg", False),
    (f"https://lastfm-img.freetls.fastly.net/i/u/64s/{H['a']}.jpg?x=1", False),
    ("https://lastfm-img.freetls.fastly.net/../../etc/passwd", False),
    ("https://www.last.fm/static/images/lastfm_avatar_applemusic.png", False),
    ("file:///etc/passwd", False), ("", False), (None, False),
])
def test_only_https_cdn_urls_are_allowed(url, ok):
    assert images.allowed(url) is ok


def test_variants_try_300x300_then_the_stored_size():
    assert images.variants(f"{CDN}/avatar70s/{H['a']}.jpg") == [big(H["a"]), small(H["a"], "avatar70s")]
    assert images.variants(big(H["a"])) == [big(H["a"])]
    assert images.variants(f"{CDN}/64s/{BLANK_ALBUM}.jpg") == [] and images.variants(None) == []


def test_normalize_sets_the_size_and_drops_blank_placeholders():
    assert images.normalize(f"{CDN}/avatar70s/{H['a']}.jpg") == big(H["a"])
    assert images.normalize(f"{CDN}/64s/{H['b']}.jpg", "174s") == f"{CDN}/174s/{H['b']}.jpg"
    assert images.normalize(f"{CDN}/64s/{BLANK_ALBUM}.jpg") is None
    assert images.normalize(f"{CDN}/avatar70s/{BLANK_ARTIST}.png") is None
    assert images.normalize("https://img.example/x.jpg") is None


def test_default_opener_keeps_no_cookies_and_checks_redirects():
    opener = images.default_opener()
    assert not any(isinstance(h, urllib.request.HTTPCookieProcessor) for h in opener.handlers)
    handler = next(h for h in opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler))
    req = urllib.request.Request(big(H["a"]))
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/x.jpg")
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(req, None, 302, "Found", {}, big(H["b"]).replace("https:", "http:"))
    assert handler.redirect_request(req, None, 302, "Found", {}, big(H["b"])).full_url == big(H["b"])


# --------------------------------------------------------------------------- cache and downloader

JPEG = b"\xff\xd8\xff\xe0 fake jpeg"


class Response:
    def __init__(self, body=JPEG, status=200, ctype="image/jpeg", length=True):
        self.status, self.body = status, body
        self.headers = {"Content-Type": ctype}
        if length:
            self.headers["Content-Length"] = str(len(body))

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Opener:
    """Answers by URL (a Response, an exception, or a callable returning either); records requests."""

    def __init__(self, answers=None, default=None):
        self.answers = answers or {}
        self.default = default
        self.calls: list[dict] = []
        self.lock = threading.Lock()

    def open(self, request, timeout=None):
        with self.lock:
            self.calls.append({"url": request.full_url, "headers": dict(request.header_items()),
                               "timeout": timeout, "at": time.monotonic()})
        answer = self.answers.get(request.full_url, self.default)
        if callable(answer):
            answer = answer()
        if isinstance(answer, BaseException):
            raise answer
        return answer or Response()

    def urls(self):
        return [c["url"] for c in self.calls]


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def cache(tmp_path, opener, **kw):
    return images.ImageCache(tmp_path / "images", opener=opener, **kw)


def test_fetch_writes_sha1_named_file_with_a_plain_user_agent(tmp_path):
    opener = Opener()
    c = cache(tmp_path, opener)
    path = c.fetch(big(H["a"]))
    assert path.read_bytes() == JPEG and path.parent == tmp_path / "images"
    import hashlib
    assert path.name == hashlib.sha1(big(H["a"]).encode()).hexdigest() + ".jpg"
    [call] = opener.calls
    assert call["headers"]["User-agent"] == f"lastfm-scrape/{__version__}"
    assert "Cookie" not in call["headers"] and call["timeout"] == 10.0
    assert c.fetch(big(H["a"])) == path and len(opener.calls) == 1        # cached: no second request
    assert c.lookup(big(H["a"])) == path and c.lookup(big(H["b"])) is None


@pytest.mark.parametrize("response, reason", [
    (Response(ctype="text/html"), "not an image"),
    (Response(ctype=""), "not an image"),
    (Response(body=b"x" * 3000), "too big"),                             # Content-Length over the cap
    (Response(body=b"x" * 3000, length=False), "too big"),               # no length: the body is capped
    (Response(status=204), "HTTP 204"),
    (urllib.error.HTTPError(big(H["a"]), 404, "Not Found", {}, None), "HTTP 404"),
    (TimeoutError("timed out"), "download failed"),
])
def test_bad_responses_are_rejected_and_remembered(tmp_path, response, reason):
    c = cache(tmp_path, Opener(default=response), max_bytes=2048)
    with pytest.raises(images.ImageError, match=reason):
        c.fetch(big(H["a"]))
    assert c.lookup(big(H["a"])) is None and c.failed(big(H["a"]))
    assert not list((tmp_path / "images").glob("*.part"))


def test_qt_unreadable_data_is_rejected(tmp_path):
    c = cache(tmp_path, Opener(), is_image=lambda data: False)
    with pytest.raises(images.ImageError, match="not a readable image"):
        c.fetch(big(H["a"]))
    assert c.lookup(big(H["a"])) is None and c.failed(big(H["a"]))


def test_refused_urls_never_reach_the_network(tmp_path):
    opener = Opener()
    c = cache(tmp_path, opener)
    for url in (big(H["a"]).replace("https:", "http:"), "https://evil.example/i/u/64s/" + H["a"] + ".jpg"):
        with pytest.raises(images.ImageError, match="not an allowed"):
            c.fetch(url)
    assert opener.calls == []


def test_failures_expire_after_a_day_and_survive_a_restart(tmp_path):
    clock = Clock()
    c = cache(tmp_path, Opener(default=urllib.error.HTTPError(big(H["a"]), 403, "x", {}, None)), clock=clock)
    with pytest.raises(images.ImageError):
        c.fetch(big(H["a"]))
    stored = json.loads((tmp_path / "images" / "failures.json").read_text())
    assert stored == {big(H["a"]): [clock.now, images.FAILURE_TTL_S, "HTTP 403"]}
    again = cache(tmp_path, Opener(), clock=clock)               # a new app session reads the file
    clock.now += images.FAILURE_TTL_S - 1
    assert again.failed(big(H["a"]))
    clock.now += 2
    assert not again.failed(big(H["a"]))
    assert again.fetch(big(H["a"])).is_file()


def test_an_image_the_cdn_lacks_is_a_dead_end_for_90_days(tmp_path):
    clock = Clock()
    for code in (404, 410):
        url = big(H["a"] if code == 404 else H["b"])
        c = cache(tmp_path, Opener(default=urllib.error.HTTPError(url, code, "x", {}, None)), clock=clock)
        with pytest.raises(images.ImageError) as exc:
            c.fetch(url)
        assert exc.value.missing and not exc.value.transient
    stored = json.loads((tmp_path / "images" / "failures.json").read_text())
    assert {v[1] for v in stored.values()} == {images.MISSING_TTL_S} == {90 * 24 * 3600}
    clock.now += images.FAILURE_TTL_S + 1                    # still remembered after a day
    assert c.failed(big(H["a"])) and c.failed(big(H["b"]))


def test_network_trouble_is_retried_sooner(tmp_path):
    clock = Clock()
    c = cache(tmp_path, Opener(default=urllib.error.URLError("no route")), clock=clock)
    with pytest.raises(images.ImageError):
        c.fetch(big(H["a"]))
    assert c.failed(big(H["a"]))
    clock.now += images.TRANSIENT_TTL_S + 1
    assert not c.failed(big(H["a"]))


def test_expired_failures_are_pruned_and_a_corrupt_file_is_ignored(tmp_path):
    clock = Clock()
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "failures.json").write_text("{not json")
    c = cache(tmp_path, Opener(default=Response(ctype="text/html")), clock=clock)
    assert not c.failed(big(H["a"]))
    with pytest.raises(images.ImageError):
        c.fetch(big(H["a"]))
    clock.now += images.FAILURE_TTL_S + 1
    with pytest.raises(images.ImageError):
        c.fetch(big(H["b"]))
    assert list(json.loads((tmp_path / "images" / "failures.json").read_text())) == [big(H["b"])]


def test_writes_are_atomic(tmp_path, monkeypatch):
    replaced = []
    real_replace = os.replace

    def spy(src, dst):
        src, dst = str(src), str(dst)
        replaced.append((src, dst, os.path.exists(dst), open(src, "rb").read()))
        real_replace(src, dst)

    monkeypatch.setattr(images.os, "replace", spy)
    path = cache(tmp_path, Opener()).fetch(big(H["a"]))
    [(src, dst, existed, content)] = replaced
    assert os.path.dirname(src) == str(tmp_path / "images") and src.endswith(".part")
    assert dst == str(path) and not existed and content == JPEG
    assert sorted(p.name for p in (tmp_path / "images").iterdir()) == [path.name]

    def broken(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(images.os, "replace", broken)
    with pytest.raises(OSError):
        cache(tmp_path, Opener()).fetch(big(H["b"]))
    assert sorted(p.name for p in (tmp_path / "images").iterdir()) == [path.name]     # no temp file left


def test_partial_files_from_a_cut_download_are_cleaned_up(tmp_path):
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "tmpabc.part").write_bytes(b"half")
    results = []
    d = images.ImageDownloader(cache(tmp_path, Opener()), lambda url, path: results.append((url, path)))
    d.request(big(H["a"]))
    wait_for(lambda: len(results) == 1)
    d.close(1)
    assert not (tmp_path / "images" / "tmpabc.part").exists()


def wait_for(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not reached in time"
        time.sleep(0.005)


def test_downloads_overlap_up_to_the_worker_count_with_spaced_starts(tmp_path):
    lock, active, overlap = threading.Lock(), [0], []

    def slow():
        with lock:
            active[0] += 1
            overlap.append(active[0])
        time.sleep(0.3)
        with lock:
            active[0] -= 1
        return Response()

    opener = Opener(default=slow)
    results = []
    d = images.ImageDownloader(cache(tmp_path, opener), lambda url, path: results.append((url, path)),
                               spacing=0.05, workers=2)
    urls = [big(h) for h in (H["a"], H["b"], H["c"])]
    for url in urls:
        d.request(url)
    wait_for(lambda: len(results) == 3)
    d.close(1)
    assert sorted(opener.urls()) == sorted(urls) and max(overlap) == 2      # two at a time, never three
    starts = sorted(c["at"] for c in opener.calls)
    assert all(b - a >= 0.05 - 0.005 for a, b in zip(starts, starts[1:]))  # starts spaced
    assert starts[2] - starts[0] >= 0.3 - 0.01                              # the third waited for a free worker
    assert sorted(url for url, _ in results) == sorted(urls) and all(path.is_file() for _, path in results)
    assert images.WORKERS == 4 and images.SPACING_S == 0.2                  # the app's defaults


def test_cache_hits_and_remembered_failures_answer_without_waiting(tmp_path):
    opener = Opener(answers={big(H["b"]): urllib.error.HTTPError(big(H["b"]), 404, "x", {}, None)})
    c = cache(tmp_path, opener)
    c.fetch(big(H["a"]))
    with pytest.raises(images.ImageError):
        c.fetch(big(H["b"]))
    results = []
    d = images.ImageDownloader(c, lambda url, path: results.append((url, path)), spacing=30, workers=1)
    started = time.monotonic()
    for url in (big(H["a"]), big(H["b"]), "http://evil.example/x.jpg"):
        d.request(url)
    wait_for(lambda: len(results) == 3)
    d.close(1)
    assert time.monotonic() - started < 5 and len(opener.calls) == 2      # only the two fetches above
    assert results == [(big(H["a"]), c.lookup(big(H["a"]))), (big(H["b"]), None), ("http://evil.example/x.jpg", None)]


def test_concurrent_requests_for_one_url_are_deduplicated(tmp_path):
    gate = threading.Event()
    opener = Opener(answers={big(H["a"]): lambda: (gate.wait(5), Response())[1]})
    results = []
    d = images.ImageDownloader(cache(tmp_path, opener), lambda url, path: results.append(url), spacing=0)
    d.request(big(H["a"]))
    wait_for(lambda: len(opener.calls) == 1)                 # in flight
    threads = [threading.Thread(target=d.request, args=(big(H["a"]),)) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    d.request(big(H["b"]))
    d.request(big(H["b"]))                                    # queued twice: once
    gate.set()
    wait_for(lambda: len(results) == 2)
    time.sleep(0.1)
    d.close(1)
    assert sorted(opener.urls()) == sorted(results) == [big(H["a"]), big(H["b"])]     # each once


def test_close_stops_the_queue_without_waiting(tmp_path):
    gate = threading.Event()
    opener = Opener(default=lambda: (gate.wait(5), Response())[1])
    results = []
    d = images.ImageDownloader(cache(tmp_path, opener), lambda url, path: results.append(url), spacing=0,
                               workers=1)
    d.request(big(H["a"]))
    d.request(big(H["b"]))
    wait_for(lambda: len(opener.calls) == 1)
    started = time.monotonic()
    d.close()
    assert time.monotonic() - started < 0.5
    d.request(big(H["c"]))                                    # ignored after close
    gate.set()
    time.sleep(0.2)
    assert opener.urls() == [big(H["a"])] and results == []   # no callback after close


# --------------------------------------------------------------------------- package rules

def test_overview_and_images_import_neither_qt_nor_fastapi():
    code = ("import sys, lastfm_scraper.desktop.overview, lastfm_scraper.desktop.images, lastfm_scraper.api.services;"
            "bad = [m for m in sys.modules if m.split('.')[0] in ('PySide6', 'fastapi', 'starlette')];"
            "sys.exit(bool(bad))")
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_image_cache_dir_setting(settings, monkeypatch):
    from lastfm_scraper.config import DATA_DIR, Settings
    assert Settings(_env_file=None).image_cache_dir == DATA_DIR / "images"
    monkeypatch.setenv("LASTFM_IMAGE_CACHE_DIR", "/tmp/elsewhere")
    assert str(Settings(_env_file=None).image_cache_dir) == "/tmp/elsewhere"


def test_prefetch_fills_the_cache_in_fallback_order_only_when_idle(tmp_path):
    missing = urllib.error.HTTPError(big(H["a"]), 404, "x", {}, None)
    opener = Opener(answers={big(H["a"]): missing})
    c = cache(tmp_path, opener)
    results = []
    d = images.ImageDownloader(c, lambda url, path: results.append((url, path)), spacing=0, workers=1)
    d.prefetch([big(H["a"]), small(H["a"])])            # 300x300 missing: the stored size instead
    d.prefetch([big(H["a"]), small(H["a"])])            # the same list again: ignored
    wait_for(lambda: c.lookup(small(H["a"])) is not None)
    wait_for(lambda: d.pending == 0)
    time.sleep(0.05)
    assert opener.urls() == [big(H["a"]), small(H["a"])]
    assert results == [(big(H["a"]), None), (small(H["a"]), c.lookup(small(H["a"])))]
    d.prefetch([big(H["a"]), small(H["a"]), big(H["c"])])   # the dead end and the cached one: no download
    d.prefetch([])
    wait_for(lambda: d.pending == 0)
    time.sleep(0.05)
    assert len(opener.calls) == 2
    d.close(1)


def test_screen_requests_go_before_prefetching(tmp_path):
    gate = threading.Event()
    opener = Opener(answers={big(H["a"]): lambda: (gate.wait(5), Response())[1]})
    results = []
    d = images.ImageDownloader(cache(tmp_path, opener), lambda url, path: results.append(url), spacing=0, workers=1)
    d.request(big(H["a"]))                              # holds the only worker
    wait_for(lambda: len(opener.calls) == 1)
    d.prefetch([big(H["b"])])
    d.prefetch([big(H["c"])])
    d.request(big(H["d"]))                              # asked later, served first
    gate.set()
    wait_for(lambda: len(results) == 4)
    d.close(1)
    assert opener.urls() == [big(H["a"]), big(H["d"]), big(H["b"]), big(H["c"])]
