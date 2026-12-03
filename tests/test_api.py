"""REST API over a database filled by a collection run against the fake site."""

import json
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from lastfm_scraper.api.app import create_app
from lastfm_scraper.collector import CallableFetcher, Collector
from tests.fake_site import FakeSite, make_user


@pytest.fixture
def site():
    user = make_user("alice", n_plays=23)
    user.loved = [(p.artist, p.track, p.at + timedelta(minutes=1)) for p in user.plays[:7]]
    user.tags = [("indie", 4), ("post-punk", 2)]
    return FakeSite(user, page_size=5)


@pytest.fixture
def client(session_factory, settings, site):
    c = Collector(session_factory, CallableFetcher(site.fetch), settings)
    assert c.run(c.create_run("alice", "full")) == "completed"
    app = create_app(settings, session_factory=session_factory, fetcher_factory=lambda: CallableFetcher(site.fetch))
    with TestClient(app, client=("127.0.0.1", 50000)) as tc:
        yield tc


def get(client, url, **params):
    r = client.get(url, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def wait_idle(client, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = get(client, "/api/collection/status")
        if not st["running"]:
            return st
        time.sleep(0.05)
    raise AssertionError("collection still running")


# --------------------------------------------------------------------------- users

def test_health(client):
    assert get(client, "/api/health")["status"] == "ok"


def test_users(client):
    page = get(client, "/api/users")
    assert page["total"] == 1 and page["items"][0]["username"] == "alice"
    detail = get(client, "/api/users/ALICE")             # case-insensitive
    assert detail["stored"]["scrobbles"] == 23 and detail["stored"]["coverage_pct"] == 100.0
    assert detail["stored"]["loved"] == 7 and detail["stored"]["tags"] == 2
    assert detail["latest_run"]["status"] == "completed"
    assert client.get("/api/users/nobody").status_code == 404


def test_profile_history(client):
    hist = get(client, "/api/users/alice/profile-history")
    assert hist["total"] == 1 and hist["items"][0]["scrobbles"] == 23


# --------------------------------------------------------------------------- scrobbles

def test_scrobbles_pagination_and_default_sort(client):
    p1 = get(client, "/api/users/alice/scrobbles", page_size=10)
    p3 = get(client, "/api/users/alice/scrobbles", page_size=10, page=3)
    assert (p1["total"], p1["pages"], len(p1["items"]), len(p3["items"])) == (23, 3, 10, 3)
    times = [s["played_at"] for s in p1["items"]]
    assert times == sorted(times, reverse=True)
    assert p1["items"][0]["track"]["artist"]["name"]


def test_scrobbles_filters(client):
    by_artist = get(client, "/api/users/alice/scrobbles", artist="radiohead")
    assert by_artist["total"] == 6
    assert all(s["track"]["artist"]["name"] == "Radiohead" for s in by_artist["items"])
    assert get(client, "/api/users/alice/scrobbles", q="bjö")["total"] == 5   # every 4th of 23 plays
    assert get(client, "/api/users/alice/scrobbles", album="Indie Hits")["total"] == 6
    assert get(client, "/api/users/alice/scrobbles", track="Song 0", artist="Radiohead")["total"] >= 1


def test_scrobbles_date_range_in_user_timezone(client):
    every = get(client, "/api/users/alice/scrobbles", page_size=500, sort="played_at")["items"]
    first_day = every[0]["played_at"][:10]
    # 'to' as a date is inclusive and interpreted in America/Chicago
    in_2025 = get(client, "/api/users/alice/scrobbles", **{"from": "2025-01-01", "to": "2025-12-31"})
    in_2026 = get(client, "/api/users/alice/scrobbles", **{"from": "2026-01-01"})
    assert (in_2025["total"], in_2026["total"]) == (12, 11)   # split at local (Chicago) midnight
    assert first_day.startswith("2025-12")
    epoch = get(client, "/api/users/alice/scrobbles", to="1700000000")
    assert epoch["total"] == 0


def test_scrobbles_sort_validation(client):
    asc = get(client, "/api/users/alice/scrobbles", sort="artist,played_at")["items"]
    names = [s["track"]["artist"]["name"].casefold() for s in asc]
    assert names == sorted(names)
    assert client.get("/api/users/alice/scrobbles", params={"sort": "password"}).status_code == 422
    assert client.get("/api/users/alice/scrobbles", params={"from": "yesterday"}).status_code == 422
    assert client.get("/api/users/alice/scrobbles", params={"from": "2026-01-02", "to": "2026-01-01"}).status_code == 422
    assert client.get("/api/users/alice/scrobbles", params={"page_size": 10_000}).status_code == 422


def test_recent(client):
    recent = get(client, "/api/users/alice/scrobbles/recent", limit=3)
    assert len(recent) == 3 and recent[0]["played_at"] >= recent[1]["played_at"]


# --------------------------------------------------------------------------- library aggregates

def test_artist_aggregates(client):
    artists = get(client, "/api/users/alice/artists")
    assert artists["total"] == 4
    top = artists["items"][0]
    assert top["scrobbles"] == 6 and top["first_played"] <= top["last_played"]
    by_name = get(client, "/api/users/alice/artists", sort="name")["items"]
    assert [a["name"] for a in by_name] == sorted((a["name"] for a in by_name), key=str.casefold)
    assert get(client, "/api/users/alice/artists", min_scrobbles=6)["total"] == 3


def test_album_and_track_aggregates(client):
    albums = get(client, "/api/users/alice/albums")["items"]
    indie = next(a for a in albums if a["name"] == "Indie Hits")
    assert indie["artist"] == "Various Artists"          # album artist from the album URL
    tracks = get(client, "/api/users/alice/tracks", artist="The Smiths")
    assert tracks["total"] > 0 and all(t["artist"] == "The Smiths" for t in tracks["items"])


def test_artist_detail(client):
    d = get(client, "/api/users/alice/artists/the smiths")
    assert d["artist"]["name"] == "The Smiths" and d["scrobbles"] == 6
    assert d["top_tracks"] and d["top_albums"][0]["name"] == "The Smiths Album"
    assert client.get("/api/users/alice/artists/nobody").status_code == 404


# --------------------------------------------------------------------------- loved, charts, reports, tags

def test_loved(client):
    loved = get(client, "/api/users/alice/loved", sort="loved_at")
    assert loved["total"] == 7
    assert loved["items"][0]["loved_at"] <= loved["items"][-1]["loved_at"]
    assert get(client, "/api/users/alice/loved", include_removed=True)["total"] == 7


def test_charts(client):
    snaps = get(client, "/api/users/alice/charts")
    assert snaps["total"] == 3
    latest = get(client, "/api/users/alice/charts/latest", kind="albums", period="ALL")
    assert latest["entries"][0]["rank"] == 1 and latest["entries"][0]["album"]["name"]
    one = get(client, f"/api/users/alice/charts/{latest['id']}")
    assert one["id"] == latest["id"]
    assert get(client, "/api/users/alice/charts", kind="tracks")["total"] == 1
    assert client.get("/api/users/alice/charts/latest", params={"kind": "albums", "period": "LAST_7_DAYS"}).status_code == 404
    assert client.get("/api/users/alice/charts/latest", params={"kind": "playlists"}).status_code == 422


def test_reports(client):
    reps = get(client, "/api/users/alice/reports")
    assert reps["total"] == 2
    week = get(client, "/api/users/alice/reports", period="week")["items"][0]
    assert week["title"] == "20 Nov 2026 - 26 Nov 2026"
    detail = get(client, f"/api/users/alice/reports/{week['id']}")
    assert detail["data"]["period"] == "week"


def test_tags(client):
    tags = get(client, "/api/users/alice/tags")["items"]
    assert [(t["name"], t["count"]) for t in tags] == [("indie", 4), ("post-punk", 2)]


# --------------------------------------------------------------------------- stats

def test_stats(client):
    summary = get(client, "/api/users/alice/stats/summary")
    assert summary["scrobbles"] == 23 and summary["artists"] == 4 and summary["daily_average"] > 0
    months = get(client, "/api/users/alice/stats/timeline", bucket="month")
    assert months["timezone"] == "America/Chicago"
    assert sum(p["scrobbles"] for p in months["points"]) == 23
    assert [p["period"] for p in months["points"]] == sorted(p["period"] for p in months["points"])
    hours = get(client, "/api/users/alice/stats/hours")
    assert len(hours) == 24 and sum(h["scrobbles"] for h in hours) == 23
    in_range = get(client, "/api/users/alice/stats/summary", **{"from": "2026-01-01"})
    assert in_range["scrobbles"] == 11


# --------------------------------------------------------------------------- exports

def test_export_json(client):
    r = client.get("/api/users/alice/export/scrobbles")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    doc = r.json()
    assert doc["username"] == "alice" and doc["dataset"] == "scrobbles" and len(doc["items"]) == 23
    assert doc["items"][0]["played_at"] <= doc["items"][-1]["played_at"]


def test_export_aggregates_and_nested_data_as_json(client):
    artists = client.get("/api/users/alice/export/artists", params={"format": "json"}).json()["items"]
    assert len(artists) == 4 and artists[0]["scrobbles"] == 6
    reports = client.get("/api/users/alice/export/reports").json()["items"]
    assert len(reports) == 2 and reports[0]["data"]["period"] in ("week", "year")


def test_export_rejects_removed_formats(client):
    for fmt in ("csv", "ndjson"):
        r = client.get("/api/users/alice/export/scrobbles", params={"format": fmt})
        assert r.status_code == 422 and "detail" in r.json()


def test_export_with_range_and_all(client):
    part = client.get("/api/users/alice/export/scrobbles", params={"from": "2026-01-01"}).json()
    assert len(part["items"]) == 11
    full = client.get("/api/users/alice/export").json()
    assert full["user"]["username"] == "alice"
    assert len(full["scrobbles"]) == 23 and len(full["loved"]) == 7 and len(full["charts"]) > 0
    assert client.get("/api/users/alice/export/passwords").status_code == 422


# --------------------------------------------------------------------------- collection control

def test_collection_start_incremental_and_status(client, site):
    user = site.users["alice"]
    newest = max(p.at for p in user.plays)
    from tests.fake_site import Play

    user.plays.append(Play("Newcomer", "Fresh", newest + timedelta(hours=2)))
    r = client.post("/api/collection/start", json={"username": "alice", "mode": "incremental",
                                                   "steps": ["scrobbles"]})
    assert r.status_code == 202
    st = wait_idle(client)
    assert st["run"]["status"] == "completed" and st["run"]["id"] == r.json()["run_id"]
    assert get(client, "/api/users/alice")["stored"]["scrobbles"] == 24
    runs = get(client, "/api/collection/runs", username="alice")
    assert runs["total"] == 2


def test_collection_captcha_pause_and_resume(client, site):
    site.challenge_at[len(site.requests) + 2] = "captcha"
    r = client.post("/api/collection/start", json={"username": "alice", "mode": "full"})
    run_id = r.json()["run_id"]
    st = wait_idle(client)
    assert st["run"]["status"] == "paused" and st["run"]["pause_reason"].startswith("captcha")
    captchas = get(client, "/api/collection/events", kind="captcha")
    assert captchas["total"] == 1 and captchas["items"][0]["run_id"] == run_id
    events = get(client, f"/api/collection/runs/{run_id}/events", order="asc", level="info,warning")
    assert events["items"][0]["kind"] == "run_created" and events["items"][-1]["kind"] == "captcha"
    r = client.post(f"/api/collection/runs/{run_id}/resume")
    assert r.status_code == 202
    assert wait_idle(client)["run"]["status"] == "completed"
    assert client.post(f"/api/collection/runs/{run_id}/resume").status_code == 409   # completed now
    assert get(client, "/api/users/alice")["stored"]["scrobbles"] == 23


def test_collection_stop_and_errors(client, site):
    import threading

    gate = threading.Event()
    original = site.fetch

    def slow(url):
        gate.wait(5)
        return original(url)

    client.app.state.manager.fetcher_factory = lambda: CallableFetcher(slow)
    r = client.post("/api/collection/start", json={"username": "alice", "mode": "full"})
    assert r.status_code == 202
    assert client.post("/api/collection/start", json={"username": "alice"}).status_code == 409
    assert client.post("/api/collection/stop").status_code == 200
    gate.set()
    st = wait_idle(client)
    assert st["run"]["status"] == "stopped"
    assert client.post("/api/collection/stop").status_code == 409
    assert client.post("/api/collection/start", json={"username": "bad name!"}).status_code == 422
    assert client.post("/api/collection/runs/9999/resume").status_code == 404
    assert client.get("/api/collection/runs/9999").status_code == 404


def test_cooldown_is_reported(client, settings):
    settings.captcha_state_file.write_text(json.dumps({"at": time.time(), "url": "https://www.last.fm/login"}))
    cd = get(client, "/api/collection/status")["captcha_cooldown"]
    assert cd["url"].endswith("/login") and cd["remaining_s"] > 0


def test_openapi_lists_all_endpoints(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert len(paths) >= 29


def test_status_sees_a_collection_in_another_process(client, settings):
    """``running`` covers every process (a CLI collect while ``serve`` answers); only a run in this
    process can be stopped here."""
    import subprocess
    import sys

    st = get(client, "/api/collection/status")
    assert (st["running"], st["in_this_process"], st["other_pid"]) == (False, False, None)
    settings.collector_lock_file.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-c", "import fcntl, sys; f = open(sys.argv[1], 'a'); fcntl.flock(f, fcntl.LOCK_EX); "
                               "print('ready', flush=True); sys.stdin.read()", str(settings.collector_lock_file)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "ready"
        st = get(client, "/api/collection/status")
        assert (st["running"], st["in_this_process"], st["other_pid"]) == (True, False, holder.pid)
        r = client.post("/api/collection/stop")
        assert r.status_code in (401, 403, 409)
        if r.status_code == 409:
            assert f"another process (PID {holder.pid})" in r.text
    finally:
        holder.stdin.close()
        holder.wait(5)
    assert get(client, "/api/collection/status")["running"] is False
