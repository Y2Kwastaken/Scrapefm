"""URL builders for the Last.fm pages the collector visits."""

from __future__ import annotations

from datetime import date
from urllib.parse import quote, urlencode

BASE_URL = "https://www.last.fm"


def _user(username: str, base: str = BASE_URL) -> str:
    return f"{base}/user/{quote(username, safe='')}"


def _q(path: str, params: dict) -> str:
    params = {k: v for k, v in params.items() if v is not None}
    return f"{path}?{urlencode(params)}" if params else path


def profile(username: str, base: str = BASE_URL) -> str:
    return _user(username, base)


def library(username: str, page: int = 1, date_from: date | None = None, date_to: date | None = None,
            base: str = BASE_URL) -> str:
    """Scrobble history, newest first. ``from``/``to`` are inclusive calendar days."""
    return _q(f"{_user(username, base)}/library", {
        "from": date_from.isoformat() if date_from else None,
        "to": date_to.isoformat() if date_to else None,
        "page": page if page > 1 else None,
    })


def loved(username: str, page: int = 1, base: str = BASE_URL) -> str:
    return _q(f"{_user(username, base)}/loved", {"page": page if page > 1 else None})


def chart(username: str, kind: str, period: str, page: int = 1, base: str = BASE_URL) -> str:
    if kind not in ("artists", "albums", "tracks"):
        raise ValueError(f"unknown chart kind {kind!r}")
    return _q(f"{_user(username, base)}/library/{kind}",
              {"date_preset": period, "page": page if page > 1 else None})


def report(username: str, period: str, base: str = BASE_URL) -> str:
    if period not in ("week", "month", "year"):
        raise ValueError(f"unknown report period {period!r}")
    return f"{_user(username, base)}/listening-report/{period}"


def tags(username: str, page: int = 1, base: str = BASE_URL) -> str:
    return _q(f"{_user(username, base)}/tags", {"page": page if page > 1 else None})
