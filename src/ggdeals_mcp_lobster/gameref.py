"""Parse the single free-form "game" string every tool accepts."""

import re
from dataclasses import dataclass
from typing import Literal

from .errors import ToolError
from .redact import redact_url

Kind = Literal["app", "sub", "bundle", "slug", "title"]

_EMPTY = (
    "give a game: a Steam app ID, Steam store URL, sub:/bundle:/slug: value, "
    "GG.deals game URL, or title"
)

_DIGITS = re.compile(r"[0-9]+")
_PREFIXED = re.compile(r"(sub|bundle|slug):(.+)", re.IGNORECASE)
# Scheme and "www." optional; the host must match exactly, so a longer host such
# as store.steampowered.com.evil.com falls through to a title.
_URL = re.compile(
    r"(?:https?://)?(?:www\.)?(store\.steampowered\.com|gg\.deals)(/[^?#]*)?(?:[?#].*)?",
    re.IGNORECASE,
)
_STEAM_PATH = re.compile(
    r"/(?:agecheck/)?(app|sub|bundle)/([0-9]+)(?:/|$)", re.IGNORECASE
)
_GG_PATH = re.compile(r"/game/([a-z0-9-]+)/?(?:/.*)?$", re.IGNORECASE)


@dataclass(frozen=True)
class GameRef:
    kind: Kind
    value: str
    raw: str


_ID = re.compile(r"[0-9]{1,10}")
_SLUG = re.compile(r"[a-z0-9-]+")


def _title(text: str) -> GameRef:
    # Title text may be a pasted API URL; never keep its secret query value.
    safe = redact_url(text)
    return GameRef("title", safe, safe)


def parse_game(raw: str) -> GameRef:
    text = raw.strip()
    if not text:
        raise ToolError("NOT_FOUND", _EMPTY)
    if _ID.fullmatch(text):
        return GameRef("app", str(int(text)), text)
    prefixed = _PREFIXED.fullmatch(text)
    if prefixed:
        kind = prefixed.group(1).lower()
        value = prefixed.group(2).strip()
        if kind == "slug":
            if _SLUG.fullmatch(value.lower()):
                return GameRef("slug", value.lower(), text)
        elif _ID.fullmatch(value):
            return GameRef(kind, str(int(value)), text)  # type: ignore[arg-type]
        return _title(text)
    url = _URL.fullmatch(text)
    if url:
        host = url.group(1).lower()
        path = url.group(2) or ""
        if host == "gg.deals":
            slug = _GG_PATH.match(path)
            if slug:
                return GameRef("slug", slug.group(1).lower(), text)
        else:
            steam = _STEAM_PATH.match(path)
            if steam and _ID.fullmatch(steam.group(2)):
                return GameRef(
                    steam.group(1).lower(),  # type: ignore[arg-type]
                    str(int(steam.group(2))),
                    text,
                )
    return _title(text)
