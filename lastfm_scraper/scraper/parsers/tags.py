"""Parser for ``/user/<name>/tags``: the tags a user has applied, with usage counts.

The page is a chartlist: each ``tr.chartlist-row`` has the tag name (a link to
``/tag/<name>``), and a count bar linking to ``/user/<name>/tags/<tag>`` whose value is
the number of uses. A looser link-based match is kept as a fallback for layout changes.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from urllib.parse import unquote_plus, urlparse

from lastfm_scraper.scraper.parsers.common import (
    Pagination,
    ParseError,
    abs_url,
    make_soup,
    page_username,
    parse_int,
    parse_pagination,
    text,
)

_TAG_HREF = re.compile(r"/user/[^/]+/tags/([^/?#]+)/?$")


@dataclass
class UserTag:
    name: str
    url: str | None = None
    count: int | None = None


@dataclass
class TagsPage:
    username: str | None
    tags: list[UserTag] = field(default_factory=list)
    pagination: Pagination = field(default_factory=Pagination)

    def to_dict(self) -> dict:
        return asdict(self)


def parse_tags(html: str) -> TagsPage:
    soup = make_soup(html)
    header = text(soup.select_one("h1.content-top-header")) or ""
    if "tag" not in header.lower():
        raise ParseError("Not a user tags page")
    content = soup.select_one(".col-main") or soup.select_one(".page-content") or soup
    tags: dict[str, UserTag] = {}
    for row in content.select("tr.chartlist-row"):
        link = row.select_one('td.chartlist-name a[href*="/tag/"]')
        if link is None:
            continue
        name = link.get("title") or text(link)
        if not name:
            continue
        user_link = row.select_one('a[href*="/tags/"]')
        bar = row.select_one("[data-stat-value]")
        count = parse_int(bar.get("data-stat-value")) if bar is not None else None
        if count is None:
            count = parse_int(text(row.select_one(".chartlist-count-bar-value")))
        tags.setdefault(name.casefold(), UserTag(
            name=name, url=abs_url(user_link["href"] if user_link is not None else link["href"]), count=count))
    if not tags:
        tags = _loose_tags(content)
    return TagsPage(username=page_username(soup), tags=list(tags.values()), pagination=parse_pagination(soup))


def _loose_tags(content) -> dict[str, UserTag]:
    """Fallback: any ``/user/<name>/tags/<tag>`` link whose text isn't just a count."""
    tags: dict[str, UserTag] = {}
    for a in content.select("a[href]"):
        m = _TAG_HREF.search(urlparse(a["href"]).path)
        if not m:
            continue
        slug = unquote_plus(m.group(1))
        label = text(a) or ""
        name = label if label and not re.fullmatch(r"[\d,.]+(\s+\w+)?", label) else slug
        if name.casefold() in tags:
            continue
        container = a.find_parent(["li", "tr"]) or a.parent
        rest = (text(container) or "").replace(name, "", 1) if container is not None else ""
        tags[name.casefold()] = UserTag(name=name, url=abs_url(a["href"]), count=parse_int(rest))
    return tags
