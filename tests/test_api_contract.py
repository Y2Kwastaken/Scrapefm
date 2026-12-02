"""API contract: every route reachable, and erroring in one consistent format."""

import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from lastfm_scraper.api.app import create_app
from lastfm_scraper.collector import CallableFetcher, Collector
from lastfm_scraper.db import ChartSnapshot, CollectionRun, ListeningReport
from tests.fake_site import FakeSite, make_user


@pytest.fixture
def client(session_factory, settings):
    user = make_user("alice", n_plays=12)
    user.loved = [(p.artist, p.track, p.at + timedelta(minutes=1)) for p in user.plays[:3]]
    user.tags = [("indie", 2)]
    site = FakeSite(user, page_size=5)
    c = Collector(session_factory, CallableFetcher(site.fetch), settings)
    assert c.run(c.create_run("alice", "full")) == "completed"
    app = create_app(settings, session_factory=session_factory, fetcher_factory=lambda: CallableFetcher(site.fetch))
    with TestClient(app, client=("127.0.0.1", 1), raise_server_exceptions=False) as tc:
        yield tc


def test_list_endpoints_share_the_page_envelope(client):
    spec = client.get("/openapi.json").json()
    schemas = spec["components"]["schemas"]
    pages = [name for name in schemas if name.startswith("Page_")]
    assert len(pages) >= 10
    for name in pages:
        assert set(schemas[name]["required"]) == {"items", "page", "page_size", "total", "pages"}, name


def test_every_get_route_answers(client, session_factory):
    with session_factory() as s:
        ids = {"snapshot_id": s.scalar(select(ChartSnapshot.id)), "report_id": s.scalar(select(ListeningReport.id)),
               "run_id": s.scalar(select(CollectionRun.id))}
    values = {"username": "alice", "artist_name": "Radiohead", "dataset": "scrobbles", **ids}
    spec = client.get("/openapi.json").json()
    checked = 0
    for path, ops in spec["paths"].items():
        if "get" not in ops:
            continue
        url = re.sub(r"\{(\w+)\}", lambda m: str(values[m.group(1)]), path)
        r = client.get(url)
        assert r.status_code == 200, (url, r.status_code, r.text[:200])
        if "/export" not in url:
            assert r.headers["content-type"].startswith("application/json"), url
        checked += 1
    assert checked == sum("get" in ops for ops in spec["paths"].values()) >= 25


@pytest.mark.parametrize("method, url, kwargs, status", [
    ("get", "/api/users/nobody", {}, 404),
    ("get", "/api/users/alice/reports/99999", {}, 404),
    ("get", "/api/users/alice/charts/99999", {}, 404),
    ("get", "/api/collection/runs/99999", {}, 404),
    ("get", "/api/users/alice/scrobbles", {"params": {"page": 0}}, 422),
    ("get", "/api/users/alice/scrobbles", {"params": {"from": "soon"}}, 422),
    ("get", "/api/users/alice/scrobbles", {"params": {"sort": "secret"}}, 422),
    ("get", "/api/users/alice/stats/timeline", {"params": {"bucket": "decade"}}, 422),
    ("get", "/api/users/alice/export/everything", {}, 422),
    ("post", "/api/collection/start", {"json": {"username": "a b"}}, 422),
    ("post", "/api/collection/start", {"json": {}}, 422),
    ("post", "/api/collection/stop", {}, 409),
    ("post", "/api/collection/stop", {"headers": {"Origin": "https://evil.example"}}, 403),
    ("get", "/api/health", {"headers": {"Host": "evil.example"}}, 400),
])
def test_errors_share_one_format(client, method, url, kwargs, status):
    r = getattr(client, method)(url, **kwargs)
    assert r.status_code == status, r.text
    body = r.json()
    assert set(body) == {"detail"}
    assert isinstance(body["detail"], str if status != 422 else (str, list))


def test_unauthenticated_error_format(session_factory, settings):
    app = create_app(settings.model_copy(update={"api_token": SecretStr("t0k3n")}), session_factory=session_factory)
    with TestClient(app) as c:
        r = c.post("/api/collection/stop")
        assert r.status_code == 401 and set(r.json()) == {"detail"}


def test_unexpected_errors_do_not_leak_internals(client, monkeypatch):
    from lastfm_scraper.api import services

    def boom(*a, **k):
        raise RuntimeError("/secret/path SELECT * FROM users")

    monkeypatch.setattr(services, "summary", boom)
    r = client.get("/api/users/alice/stats/summary")
    assert r.status_code == 500 and r.json() == {"detail": "internal server error"}
