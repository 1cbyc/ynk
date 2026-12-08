"""Instagram input resolver for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from ynk.core.models import Target

_USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_SHORTCODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,64}$")
_POST_PREFIXES = {"p", "reel", "reels", "tv"}
_RESERVED_PATHS = {
    "explore",
    "accounts",
    "direct",
    "stories",
    "about",
    "developer",
    "legal",
    "directory",
    "graphql",
    "api",
}
_VALID_HOSTS = {
    "instagram.com",
    "www.instagram.com",
    "m.instagram.com",
    "instagr.am",
    "www.instagr.am",
}


class ResolveError(ValueError):
    """Raised when an input cannot be resolved to an Instagram target."""


def resolve_one(raw: str) -> Target:
    text = raw.strip()
    if not text:
        raise ResolveError("Empty input.")

    lower = text.lower()
    if "://" in text or lower.startswith(
        ("instagram.com/", "www.instagram.com/", "m.instagram.com/", "instagr.am/")
    ):
        return _resolve_url(text)

    if text.startswith("/"):
        return _resolve_path(text, raw)

    candidate = text.lstrip("@").strip("/")
    if "/" in candidate:
        raise ResolveError(f"Invalid Instagram target: {raw!r}")

    if not _is_valid_username(candidate):
        raise ResolveError(f"Invalid Instagram username: {raw!r}")

    return Target(kind="profile", value=candidate.lower())


def resolve_many(text: str) -> list[Target]:
    tokens = [tok.strip() for tok in re.split(r"[\s,]+", text) if tok.strip()]
    if not tokens:
        raise ResolveError("No targets provided.")
    targets: list[Target] = []
    seen: set[tuple[str, str]] = set()
    for token in tokens:
        target = resolve_one(token)
        key = (target.kind, target.value)
        if key not in seen:
            seen.add(key)
            targets.append(target)
    return targets


def _resolve_url(raw: str) -> Target:
    normalized = raw if "://" in raw else f"https://{raw}"
    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower()
    if host not in _VALID_HOSTS:
        raise ResolveError(f"Not an Instagram URL: {raw!r}")
    return _resolve_path(parsed.path, raw)


def _resolve_path(path: str, raw: str) -> Target:
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        raise ResolveError(f"Instagram URL has no profile or post path: {raw!r}")

    first = segments[0].lower()
    if first in _POST_PREFIXES:
        if len(segments) < 2 or not _SHORTCODE_RE.match(segments[1]):
            raise ResolveError(f"Invalid Instagram post/reel shortcode in: {raw!r}")
        return Target(kind="post", value=segments[1])

    if len(segments) >= 3 and segments[1].lower() in _POST_PREFIXES:
        if not _SHORTCODE_RE.match(segments[2]):
            raise ResolveError(f"Invalid Instagram post/reel shortcode in: {raw!r}")
        return Target(kind="post", value=segments[2])

    if first in _RESERVED_PATHS:
        raise ResolveError(f"Unsupported Instagram path: {raw!r}")

    username = segments[0].lstrip("@")
    if not _is_valid_username(username):
        raise ResolveError(f"Invalid Instagram username in path: {raw!r}")

    return Target(kind="profile", value=username.lower())


def _is_valid_username(username: str) -> bool:
    if not _USERNAME_RE.match(username):
        return False
    return not (username.startswith(".") or username.endswith(".") or ".." in username)
