"""API access control.

Two modes, chosen by whether ``LASTFM_API_TOKEN`` is set:

* **No token (default, localhost-only):** collection control (start/stop/resume) is accepted
  only from a loopback client, and never from a browser page on another origin (CSRF): a
  request carrying an ``Origin`` header for a non-loopback host is refused. Reads are open,
  since the server only listens on 127.0.0.1 by default.
* **Token:** control endpoints require ``Authorization: Bearer <token>``; with
  ``LASTFM_API_AUTH_READS=true`` every data endpoint does too.

Independently, :class:`HostHeaderMiddleware` rejects requests whose ``Host`` header isn't in
``LASTFM_API_ALLOWED_HOSTS`` (DNS-rebinding protection: a malicious site resolving its own
name to 127.0.0.1 can't talk to the API from a victim's browser).
"""

from __future__ import annotations

import ipaddress
import secrets
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.types import ASGIApp, Receive, Scope, Send

bearer = HTTPBearer(auto_error=False, description="LASTFM_API_TOKEN (only when the server is configured with one)")

LOOPBACK_NAMES = {"localhost", "ip6-localhost"}


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    host = host.strip("[]").lower()
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _host_of(value: str) -> str | None:
    try:
        return urlsplit(value if "//" in value else f"//{value}").hostname
    except ValueError:
        return None


def _check_token(request: Request, credentials: HTTPAuthorizationCredentials | None) -> None:
    token = request.app.state.settings.api_token
    supplied = credentials.credentials if credentials and credentials.scheme.lower() == "bearer" else None
    if supplied is None:
        raise HTTPException(401, "authentication required: send 'Authorization: Bearer <token>'",
                            headers={"WWW-Authenticate": "Bearer"})
    if not secrets.compare_digest(supplied.encode(), token.get_secret_value().encode()):
        raise HTTPException(401, "invalid API token", headers={"WWW-Authenticate": "Bearer"})


def require_control(request: Request,
                    credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:
    """Guard for endpoints that start/stop/resume the browser collector."""
    settings = request.app.state.settings
    if settings.api_token is not None:
        _check_token(request, credentials)
        return
    client = request.client.host if request.client else None
    if not is_loopback(client):
        raise HTTPException(403, "collection control is limited to localhost; set LASTFM_API_TOKEN to allow "
                                 "remote clients")
    origin = request.headers.get("origin")
    if origin and origin != "null" and not is_loopback(_host_of(origin)):
        raise HTTPException(403, f"cross-origin request from {origin} refused")
    if origin == "null":
        raise HTTPException(403, "requests from opaque origins are refused")


def require_read(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:
    """Guard for data endpoints: open unless a token is configured with api_auth_reads."""
    settings = request.app.state.settings
    if settings.api_token is not None and settings.api_auth_reads:
        _check_token(request, credentials)


class HostHeaderMiddleware:
    """Reject requests whose Host isn't allowed (IPv6-aware, unlike a naive split on ':')."""

    def __init__(self, app: ASGIApp, allowed_hosts: list[str]) -> None:
        self.app = app
        self.allow_all = "*" in allowed_hosts
        self.allowed = {h.strip("[]").lower() for h in allowed_hosts}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket") and not self.allow_all:
            host_header = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"host"), "")
            host = (_host_of(host_header) or "").lower()
            if host not in self.allowed:
                response = JSONResponse({"detail": f"host {host_header!r} is not allowed "
                                                   "(LASTFM_API_ALLOWED_HOSTS)"}, status_code=400)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
