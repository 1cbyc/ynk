"""Instagram, Threads, YouTube & Twitter/X resolver for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from ynk.core.models import Target

_USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_TWITTER_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,50}$")
_TWEET_ID_RE = re.compile(r"^\d{1,20}$")
_YOUTUBE_HANDLE_RE = re.compile(r"^[A-Za-z0-9._-]{2,64}$")
_YOUTUBE_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_PLAYLIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,64}$")
_YOUTUBE_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{20,32}$")
_SHORTCODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,64}$")
_POST_PREFIXES = {"p", "reel", "reels", "tv"}
_THREADS_POST_PREFIXES = {"t", "post"}
_THREADS_PROFILE_TABS = {"media", "replies", "reposts"}
_YOUTUBE_VIDEO_PREFIXES = {"shorts", "embed", "live", "v"}
_YOUTUBE_CHANNEL_TABS = {"videos", "shorts", "streams", "featured", "playlists", "releases"}
_YOUTUBE_RESERVED_PATHS = {
    "results",
    "feed",
    "gaming",
    "premium",
    "account",
    "about",
    "howyoutubeworks",
    "creators",
    "ads",
    "t",
    "logout",
    "signin",
}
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
_TWITTER_RESERVED_PATHS = {
    "login",
    "logout",
    "signup",
    "search",
    "explore",
    "notifications",
    "messages",
    "settings",
    "home",
    "about",
    "privacy",
    "tos",
    "i",
    "intent",
    "help",
    "who_to_follow",
    "lists",
    "moments",
    "communities",
    "hashtag",
    "share",
    "compose",
    "account",
    "premium",
    "jobs",
    "bookmarks",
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
_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}
_TWITTER_HOSTS = {
    "twitter.com",
    "www.twitter.com",
    "mobile.twitter.com",
    "m.twitter.com",
    "x.com",
    "www.x.com",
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
    "youtube.com/",
    "www.youtube.com/",
    "m.youtube.com/",
    "music.youtube.com/",
    "youtu.be/",
    "www.youtu.be/",
    "twitter.com/",
    "www.twitter.com/",
    "mobile.twitter.com/",
    "m.twitter.com/",
    "x.com/",
    "www.x.com/",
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
    if lower.startswith("youtube:"):
        return _resolve_youtube_shorthand(text[len("youtube:") :], raw)
    if lower.startswith("yt:"):
        return _resolve_youtube_shorthand(text[len("yt:") :], raw)
    if lower.startswith("twitter:") or lower.startswith("x:"):
        prefix = "twitter:" if lower.startswith("twitter:") else "x:"
        return _resolve_twitter_shorthand(text[len(prefix) :], raw)

    if "://" in text or lower.startswith(_SCHEMELESS_PREFIXES) or lower in _TWITTER_HOSTS:
        return _resolve_url(text)

    if text.startswith("/"):
        return _resolve_instagram_path(text, raw)

    candidate = text.lstrip("@").strip("/")
    if "/" in candidate:
        raise ResolveError(f"Invalid Instagram, Threads, or YouTube target: {raw!r}")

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


def _resolve_youtube_shorthand(body: str, raw: str) -> Target:
    cleaned = body.strip()
    if not cleaned:
        raise ResolveError(f"Empty YouTube target: {raw!r}")
    if cleaned.lower().startswith("playlist:"):
        pid = cleaned[len("playlist:") :].strip()
        if not _YOUTUBE_PLAYLIST_ID_RE.match(pid):
            raise ResolveError(f"Invalid YouTube playlist ID: {raw!r}")
        return Target(kind="profile", value=f"playlist:{pid}", platform="youtube")
    if cleaned.startswith("@"):
        handle = cleaned.lstrip("@")
        if not _YOUTUBE_HANDLE_RE.match(handle):
            raise ResolveError(f"Invalid YouTube handle: {raw!r}")
        return Target(kind="profile", value=handle.lower(), platform="youtube")
    if _YOUTUBE_VIDEO_ID_RE.match(cleaned):
        return Target(kind="post", value=cleaned, platform="youtube")
    if "/" in cleaned:
        return _resolve_youtube_url_parts("youtube.com", f"/{cleaned.lstrip('/')}", "", raw)
    if _YOUTUBE_HANDLE_RE.match(cleaned):
        return Target(kind="profile", value=cleaned.lower(), platform="youtube")
    raise ResolveError(f"Invalid YouTube target: {raw!r}")


def _resolve_url(raw: str) -> Target:
    normalized = raw if "://" in raw else f"https://{raw}"
    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower()
    if host in _INSTAGRAM_HOSTS:
        return _resolve_instagram_path(parsed.path, raw)
    if host in _THREADS_HOSTS:
        return _resolve_threads_path(parsed.path, raw)
    if host in _YOUTUBE_HOSTS:
        return _resolve_youtube_url_parts(host, parsed.path, parsed.query, raw)
    if host in _TWITTER_HOSTS:
        return _resolve_twitter_path(parsed.path, raw)
    raise ResolveError(f"Not an Instagram, Threads, YouTube, or Twitter URL: {raw!r}")


def _resolve_youtube_url_parts(host: str, path: str, query: str, raw: str) -> Target:
    segments = [seg for seg in path.split("/") if seg]
    params = parse_qs(query)

    if host in {"youtu.be", "www.youtu.be"}:
        if not segments or not _YOUTUBE_VIDEO_ID_RE.match(segments[0]):
            raise ResolveError(f"Invalid youtu.be video URL: {raw!r}")
        return Target(kind="post", value=segments[0], platform="youtube")

    if not segments:
        raise ResolveError(f"YouTube URL has no video, playlist, or channel path: {raw!r}")

    first = segments[0].lower()
    if first == "watch":
        video_ids = params.get("v")
        if video_ids and _YOUTUBE_VIDEO_ID_RE.match(video_ids[0]):
            return Target(kind="post", value=video_ids[0], platform="youtube")
        raise ResolveError(f"Invalid YouTube watch URL (missing v= ID): {raw!r}")

    if first == "playlist":
        list_ids = params.get("list")
        if list_ids and _YOUTUBE_PLAYLIST_ID_RE.match(list_ids[0]):
            return Target(kind="profile", value=f"playlist:{list_ids[0]}", platform="youtube")
        raise ResolveError(f"Invalid YouTube playlist URL (missing list= ID): {raw!r}")

    if first in _YOUTUBE_VIDEO_PREFIXES:
        if len(segments) >= 2 and _YOUTUBE_VIDEO_ID_RE.match(segments[1]):
            return Target(kind="post", value=segments[1], platform="youtube")
        raise ResolveError(f"Invalid YouTube video ID in URL: {raw!r}")

    if first == "channel":
        if len(segments) >= 2 and _YOUTUBE_CHANNEL_ID_RE.match(segments[1]):
            return Target(kind="profile", value=f"channel/{segments[1]}", platform="youtube")
        raise ResolveError(f"Invalid YouTube channel ID in URL: {raw!r}")

    if first in {"c", "user"}:
        if len(segments) >= 2 and _YOUTUBE_HANDLE_RE.match(segments[1]):
            return Target(kind="profile", value=f"{first}/{segments[1]}", platform="youtube")
        raise ResolveError(f"Invalid YouTube channel path: {raw!r}")

    if segments[0].startswith("@"):
        handle = segments[0].lstrip("@")
        if not _YOUTUBE_HANDLE_RE.match(handle):
            raise ResolveError(f"Invalid YouTube channel handle: {raw!r}")
        if len(segments) >= 2 and segments[1].lower() not in _YOUTUBE_CHANNEL_TABS:
            raise ResolveError(f"Unsupported YouTube channel tab: {raw!r}")
        return Target(kind="profile", value=handle.lower(), platform="youtube")

    if first in _YOUTUBE_RESERVED_PATHS:
        raise ResolveError(f"Unsupported YouTube path: {raw!r}")

    raise ResolveError(f"Unsupported YouTube URL: {raw!r}")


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


def _resolve_twitter_shorthand(body: str, raw: str) -> Target:
    cleaned = body.strip()
    if not cleaned:
        raise ResolveError(f"Empty Twitter target: {raw!r}")
    if cleaned.startswith("/") or "/" in cleaned:
        return _resolve_twitter_path(cleaned, raw)
    # bare tweet ID
    if _TWEET_ID_RE.match(cleaned):
        return Target(kind="post", value=cleaned, platform="twitter")
    handle = cleaned.lstrip("@")
    if not _TWITTER_HANDLE_RE.match(handle) or handle.lower() in _TWITTER_RESERVED_PATHS:
        raise ResolveError(f"Invalid Twitter username: {raw!r}")
    return Target(kind="profile", value=handle.lower(), platform="twitter")


def _resolve_twitter_path(path: str, raw: str) -> Target:
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        raise ResolveError(f"Twitter URL has no profile or tweet path: {raw!r}")

    first = segments[0].lower()

    if first == "i" and len(segments) >= 3 and segments[-2].lower() in {"status", "statuses"}:
        tweet_id = segments[-1]
        if not _TWEET_ID_RE.match(tweet_id):
            raise ResolveError(f"Invalid Twitter tweet ID in URL: {raw!r}")
        return Target(kind="post", value=tweet_id, platform="twitter")

    if len(segments) >= 2 and segments[1].lower() in {"status", "statuses"}:
        if len(segments) < 3 or not _TWEET_ID_RE.match(segments[2]):
            raise ResolveError(f"Invalid Twitter tweet URL: {raw!r}")
        handle = segments[0].lstrip("@")
        if not _TWITTER_HANDLE_RE.match(handle) or handle.lower() in _TWITTER_RESERVED_PATHS:
            raise ResolveError(f"Invalid Twitter tweet URL: {raw!r}")
        return Target(
            kind="post",
            value=segments[2],
            platform="twitter",
            username=handle.lower(),
        )

    if first in _TWITTER_RESERVED_PATHS:
        raise ResolveError(f"Unsupported Twitter path: {raw!r}")

    handle = segments[0].lstrip("@")
    if not _TWITTER_HANDLE_RE.match(handle) or handle.lower() in _TWITTER_RESERVED_PATHS:
        raise ResolveError(f"Invalid Twitter username in path: {raw!r}")
    return Target(kind="profile", value=handle.lower(), platform="twitter")
