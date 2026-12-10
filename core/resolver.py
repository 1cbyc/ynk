"""Instagram and Meta Threads input resolver for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from ynk.core.models import Target

_USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_SHORTCODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,64}$")
_POST_PREFIXES = {"p", "reel", "reels", "tv"}
_THREADS_POST_PREFIXES = {"t", "post"}
_THREADS_PROFILE_TABS = {"media", "replies", "reposts"}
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
_THREADS_RESERVED_PATHS = {
    "login",
    "search",
    "activity",
    "settings",
    "explore",
    "about",
    "privacy",
    "terms",
    "api",
    "graphql",
    "following",
    "for_you",
    "liked",
    "saved",
    "intent",
}
_INSTAGRAM_HOSTS = {
    "instagram.com",
    "www.instagram.com",
    "m.instagram.com",
    "instagr.am",
    "www.instagr.am",
}
_THREADS_HOSTS = {
    "threads.net",
    "www.threads.net",
    "m.threads.net",
    "threads.com",
    "www.threads.com",
    "m.threads.com",
}
_SCHEMELESS_PREFIXES = (
    "instagram.com/",
    "www.instagram.com/",
    "m.instagram.com/",
    "instagr.am/",
    "www.instagr.am/",
    "threads.net/",
    "www.threads.net/",
    "m.threads.net/",
    "threads.com/",
    "www.threads.com/",
    "m.threads.com/",
)


class ResolveError(ValueError):
    pass


def resolve_one(raw: str) -> Target:
    text = raw.strip()
    if not text:
        raise ResolveError("Empty input.")

    lower = text.lower()
    if lower.startswith("threads:"):
        return _resolve_threads_shorthand(text[len("threads:") :], raw)

    if "://" in text or lower.startswith(_SCHEMELESS_PREFIXES):
        return _resolve_url(text)

    if text.startswith("/"):
        return _resolve_instagram_path(text, raw)

    candidate = text.lstrip("@").strip("/")
    if "/" in candidate:
        raise ResolveError(f"Invalid Instagram or Threads target: {raw!r}")

    if not _is_valid_username(candidate):
        raise ResolveError(f"Invalid Instagram username: {raw!r}")

    return Target(kind="profile", value=candidate.lower(), platform="instagram")


def resolve_many(text: str) -> list[Target]:
    tokens = [tok.strip() for tok in re.split(r"[\s,]+", text) if tok.strip()]
    if not tokens:
        raise ResolveError("No targets provided.")
    targets: list[Target] = []
    seen: set[tuple[str, str, str]] = set()
    for token in tokens:
        target = resolve_one(token)
        key = (target.platform, target.kind, target.value)
        if key not in seen:
            seen.add(key)
            targets.append(target)
    return targets


def _resolve_threads_shorthand(body: str, raw: str) -> Target:
    cleaned = body.strip()
    if not cleaned:
        raise ResolveError(f"Empty Threads target: {raw!r}")
    if cleaned.startswith("/") or "/" in cleaned:
        return _resolve_threads_path(cleaned, raw)
    username = cleaned.lstrip("@")
    if not _is_valid_username(username) or username.lower() in _THREADS_RESERVED_PATHS:
        raise ResolveError(f"Invalid Threads username: {raw!r}")
    return Target(kind="profile", value=username.lower(), platform="threads")


def _resolve_url(raw: str) -> Target:
    normalized = raw if "://" in raw else f"https://{raw}"
    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower()
    if host in _INSTAGRAM_HOSTS:
        return _resolve_instagram_path(parsed.path, raw)
    if host in _THREADS_HOSTS:
        return _resolve_threads_path(parsed.path, raw)
    raise ResolveError(f"Not an Instagram or Threads URL: {raw!r}")


def _resolve_instagram_path(path: str, raw: str) -> Target:
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        raise ResolveError(f"Instagram URL has no profile or post path: {raw!r}")

    first = segments[0].lower()
    if first in _POST_PREFIXES:
        if len(segments) < 2 or not _SHORTCODE_RE.match(segments[1]):
            raise ResolveError(f"Invalid Instagram post/reel shortcode in: {raw!r}")
        return Target(kind="post", value=segments[1], platform="instagram")

    if len(segments) >= 3 and segments[1].lower() in _POST_PREFIXES:
        if not _SHORTCODE_RE.match(segments[2]):
            raise ResolveError(f"Invalid Instagram post/reel shortcode in: {raw!r}")
        return Target(kind="post", value=segments[2], platform="instagram")

    if first in _RESERVED_PATHS:
        raise ResolveError(f"Unsupported Instagram path: {raw!r}")

    username = segments[0].lstrip("@")
    if not _is_valid_username(username):
        raise ResolveError(f"Invalid Instagram username in path: {raw!r}")

    return Target(kind="profile", value=username.lower(), platform="instagram")


def _resolve_threads_path(path: str, raw: str) -> Target:
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        raise ResolveError(f"Threads URL has no profile or post path: {raw!r}")

    first = segments[0].lower()
    if first in _THREADS_POST_PREFIXES:
        if len(segments) < 2 or not _SHORTCODE_RE.match(segments[1]):
            raise ResolveError(f"Invalid Threads post shortcode in: {raw!r}")
        return Target(kind="post", value=segments[1], platform="threads")

    if len(segments) >= 3 and segments[1].lower() in _THREADS_POST_PREFIXES:
        owner = segments[0].lstrip("@")
        code = segments[2]
        if not _is_valid_username(owner) or owner.lower() in _THREADS_RESERVED_PATHS:
            raise ResolveError(f"Invalid Threads username in path: {raw!r}")
        if not _SHORTCODE_RE.match(code):
            raise ResolveError(f"Invalid Threads post shortcode in: {raw!r}")
        return Target(
            kind="post",
            value=code,
            platform="threads",
            username=owner.lower(),
        )

    if first in _THREADS_RESERVED_PATHS:
        raise ResolveError(f"Unsupported Threads path: {raw!r}")

    username = segments[0].lstrip("@")
    if not _is_valid_username(username) or username.lower() in _THREADS_RESERVED_PATHS:
        raise ResolveError(f"Invalid Threads username in path: {raw!r}")

    if len(segments) >= 2 and segments[1].lower() not in _THREADS_PROFILE_TABS:
        raise ResolveError(f"Unsupported Threads profile path: {raw!r}")

    return Target(kind="profile", value=username.lower(), platform="threads")


def _is_valid_username(username: str) -> bool:
    if not _USERNAME_RE.match(username):
        return False
    return not (username.startswith(".") or username.endswith(".") or ".." in username)
