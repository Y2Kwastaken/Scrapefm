"""API access control: localhost-only default, CSRF/DNS-rebinding guards, bearer tokens."""

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from lastfm_scraper.api.app import create_app
from lastfm_scraper.api.security import is_loopback
from lastfm_scraper.collector import CallableFetcher
from tests.fake_site import FakeSite, make_user

LOCAL = ("127.0.0.1", 50000)
REMOTE = ("203.0.113.7", 50000)


@pytest.fixture
def make_client(session_factory, settings):
    site = FakeSite(make_user("alice", n_plays=5), page_size=5)
    clients = []

    def build(client=LOCAL, base_url="http://127.0.0.1", **overrides):
        app = create_app(settings.model_copy(update=overrides), session_factory=session_factory,
                         fetcher_factory=lambda: CallableFetcher(site.fetch))
        tc = TestClient(app, client=client, base_url=base_url)
        tc.__enter__()
        clients.append(tc)
        return tc

    yield build
    for tc in clients:
        tc.app.state.manager.wait(10)
        tc.__exit__(None, None, None)


# --------------------------------------------------------------------------- default: no token

def test_loopback_detection():
    assert all(is_loopback(h) for h in ("127.0.0.1", "127.8.9.10", "::1", "[::1]", "localhost"))
    assert not any(is_loopback(h) for h in ("203.0.113.7", "example.com", "", None, "0.0.0.0"))


def test_control_from_localhost_is_allowed(make_client):
    c = make_client()
    assert c.post("/api/collection/stop").status_code == 409            # passed auth; nothing running
    r = c.post("/api/collection/start", json={"username": "alice", "steps": ["profile"]})
    assert r.status_code == 202


def test_control_from_remote_client_is_refused_without_token(make_client):
    c = make_client(client=REMOTE)
    for method, path in (("post", "/api/collection/start"), ("post", "/api/collection/stop"),
                         ("post", "/api/collection/runs/1/resume")):
        r = getattr(c, method)(path, json={"username": "alice"})
        assert r.status_code == 403 and "localhost" in r.json()["detail"]
    assert c.get("/api/collection/status").status_code == 200           # reads stay open by default


@pytest.mark.parametrize("origin, ok", [
    ("https://evil.example", False), ("null", False),
    ("http://127.0.0.1:8000", True), ("http://localhost:8000", True),
])
def test_cross_origin_control_is_refused(make_client, origin, ok):
    r = make_client().post("/api/collection/stop", headers={"Origin": origin})
    assert r.status_code == (409 if ok else 403)


@pytest.mark.parametrize("host, status", [
    ("127.0.0.1:8000", 200), ("localhost", 200), ("[::1]:8000", 200),
    ("evil.example", 400), ("attacker.example:8000", 400),
])
def test_host_header_allow_list(make_client, host, status):
    r = make_client().get("/api/health", headers={"Host": host})
    assert r.status_code == status
    if status == 400:
        assert "not allowed" in r.json()["detail"]


def test_host_check_can_be_disabled(make_client):
    c = make_client(api_allowed_hosts=["*"])
    assert c.get("/api/health", headers={"Host": "anything.example"}).status_code == 200


# --------------------------------------------------------------------------- token mode

TOKEN = "s3cret-token-value"


def test_token_required_for_control(make_client):
    c = make_client(client=REMOTE, api_token=SecretStr(TOKEN))
    r = c.post("/api/collection/stop")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert c.post("/api/collection/stop", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.post("/api/collection/stop", headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401
    ok = c.post("/api/collection/stop", headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 409                                          # authenticated; nothing running


def test_token_also_applies_to_localhost(make_client):
    c = make_client(api_token=SecretStr(TOKEN))
    assert c.post("/api/collection/stop").status_code == 401


def test_reads_open_unless_configured(make_client):
    open_reads = make_client(api_token=SecretStr(TOKEN))
    assert open_reads.get("/api/users").status_code == 200
    locked = make_client(api_token=SecretStr(TOKEN), api_auth_reads=True)
    assert locked.get("/api/users").status_code == 401
    assert locked.get("/api/collection/status").status_code == 401
    assert locked.get("/api/users", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    assert locked.get("/api/health").status_code == 200                  # health is always open


def test_empty_token_is_rejected(session_factory, settings):
    with pytest.raises(ValueError, match="empty"):
        create_app(settings.model_copy(update={"api_token": SecretStr("  ")}), session_factory=session_factory)


def test_openapi_declares_bearer_scheme(make_client):
    spec = make_client().get("/openapi.json").json()
    assert "HTTPBearer" in spec["components"]["securitySchemes"]
    start = spec["paths"]["/api/collection/start"]["post"]
    assert {"HTTPBearer": []} in start["security"]


# --------------------------------------------------------------------------- serve command

def test_serve_refuses_public_bind_without_token(monkeypatch):
    from lastfm_scraper import cli

    started = []
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: started.append(k))
    assert cli.main(["serve", "--host", "0.0.0.0"]) == 2
    assert started == []
    assert cli.main(["serve", "--host", "127.0.0.1"]) == 0 and started
