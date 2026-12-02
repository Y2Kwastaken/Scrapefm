"""BeautifulSoup + lxml parsers for Last.fm user pages. Pure functions: HTML in, dataclasses out."""

from lastfm_scraper.scraper.parsers.common import Pagination, ParseError
from lastfm_scraper.scraper.parsers.library import (
    parse_library,
    parse_loved,
    parse_top_albums,
    parse_top_artists,
    parse_top_tracks,
)
from lastfm_scraper.scraper.parsers.listening_report import ListeningReport, ReportUnavailable, parse_listening_report
from lastfm_scraper.scraper.parsers.profile import UserProfile, parse_profile
from lastfm_scraper.scraper.parsers.tags import TagsPage, UserTag, parse_tags
from lastfm_scraper.scraper.parsers.types import ChartPage, ChartRow

__all__ = [
    "ChartPage",
    "ChartRow",
    "ListeningReport",
    "Pagination",
    "ParseError",
    "ReportUnavailable",
    "TagsPage",
    "UserProfile",
    "UserTag",
    "parse_library",
    "parse_listening_report",
    "parse_loved",
    "parse_profile",
    "parse_tags",
    "parse_top_albums",
    "parse_top_artists",
    "parse_top_tracks",
]
