from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import timezone
from pathlib import Path
from typing import Any, Protocol

import instaloader
from instaloader.exceptions import (
    BadCredentialsException,
    ConnectionException,
    InstaloaderException,
    LoginRequiredException,
    PrivateProfileNotFollowedException,
    ProfileNotExistsException,
    QueryReturnedNotFoundException,
    TooManyRequestsException,
    TwoFactorAuthRequiredException,
)

from ynk.config import get_session_file
from ynk.core.models import MediaItem, ProfileInfo, Source, VideoVariant

# Built by github.com/1cbyc

logger = logging.getLogger("ynk.adapter")


class AdapterError(Exception):
    pass


class PrivateProfileError(AdapterError):
    pass


class NotFoundError(AdapterError):
    pass


class ProfileNotFoundError(NotFoundError):
    pass


class LoginRequiredError(AdapterError):
    pass


class RateLimitError(AdapterError):
    pass


class TwoFactorRequiredError(AdapterError):
    pass


class AuthenticationError(AdapterError):
    pass


class InstagramAdapter(Protocol):
    def get_logged_in_user(self) -> str | None: ...

    def login(self, username: str, password: str, session_file: Path | None = None) -> None: ...

    def complete_2fa(self, username: str, code: str, session_file: Path | None = None) -> None: ...

    def import_cookies(
        self,
        cookies: dict[str, str],
        username: str | None = None,
        session_file: Path | None = None,
    ) -> str: ...

    def logout(self, target: str | Path | None = None) -> None: ...

    def get_profile(self, username: str) -> ProfileInfo: ...

    def iter_profile_media(
        self,
        username: str,
        sources: Iterable[Source],
    ) -> Iterator[MediaItem]: ...

    def get_post_media(self, shortcode: str) -> list[MediaItem]: ...

    def download_stream(
        self,
        url: str,
        dest_path: Path,
        on_progress: Callable[[int, int | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> int: ...


class InstaloaderAdapter:
    def __init__(self, session_username: str | None = None) -> None:
        self._loader = instaloader.Instaloader(
            download_pictures=False,
            download_videos=True,
            download_video_thumbnails=False,
            download_geotags=False,
            download_comments=False,
            save_metadata=False,
            compress_json=False,
            quiet=True,
            max_connection_attempts=3,
        )
        self._username: str | None = None
        if session_username:
            self.load_session(session_username)

    def load_session(self, username: str, session_file: Path | None = None) -> bool:
        clean = username.strip().lstrip("@").lower()
        target_file = session_file or get_session_file(clean)
        if not target_file.exists():
            return False
        try:
            self._loader.load_session_from_file(clean, filename=str(target_file))
            self._username = clean
            return True
        except Exception as exc:
            logger.warning("Failed to load session for %s: %s", clean, exc)
            return False

    def get_logged_in_user(self) -> str | None:
        if self._username:
            return self._username
        return self._loader.context.username

    def login(self, username: str, password: str, session_file: Path | None = None) -> None:
        clean = username.strip().lstrip("@").lower()
        try:
            self._loader.login(clean, password)
        except TwoFactorAuthRequiredException as exc:
            raise TwoFactorRequiredError("Two-factor authentication code required.") from exc
        except BadCredentialsException as exc:
            raise AuthenticationError("Invalid Instagram username or password.") from exc
        except Exception as exc:
            self._translate_exception(exc)
        self._save_session(clean, session_file)

    def complete_2fa(self, username: str, code: str, session_file: Path | None = None) -> None:
        clean = username.strip().lstrip("@").lower()
        try:
            self._loader.two_factor_login(code.strip())
        except BadCredentialsException as exc:
            raise AuthenticationError("Invalid 2FA verification code.") from exc
        except Exception as exc:
            self._translate_exception(exc)
        self._save_session(clean, session_file)

    def import_cookies(
        self,
        cookies: dict[str, str],
        username: str | None = None,
        session_file: Path | None = None,
    ) -> str:
        clean_cookies = {str(k): str(v) for k, v in cookies.items() if k and v is not None}
        if not clean_cookies.get("sessionid") or not clean_cookies.get("csrftoken"):
            raise AuthenticationError(
                "Browser cookies are missing an active Instagram session "
                "(`sessionid` / `csrftoken`)."
            )
        clean_hint = (username or "").strip().lstrip("@").lower()
        hint = clean_hint or clean_cookies.get("ds_user_id") or "_browser_"
        candidate = instaloader.Instaloader(
            download_pictures=False,
            download_videos=True,
            download_video_thumbnails=False,
            download_geotags=False,
            download_comments=False,
            save_metadata=False,
            compress_json=False,
            quiet=True,
            max_connection_attempts=3,
        )
        try:
            candidate.load_session(hint, clean_cookies)
            verified = candidate.test_login()
        except AdapterError:
            raise
        except Exception as exc:
            self._translate_exception(exc)
            verified = None

        if not verified:
            raise AuthenticationError(
                "Instagram rejected the imported browser session (expired or logged out). "
                "Open instagram.com in your browser, sign in, and try again."
            )

        resolved_user = str(verified).strip().lstrip("@").lower()
        candidate.context.username = resolved_user
        self._loader = candidate
        self._save_session(resolved_user, session_file)
        return resolved_user

    def logout(self, target: str | Path | None = None) -> None:
        session_file: Path | None = None
        if isinstance(target, Path):
            session_file = target
        else:
            clean = (target or self._username or "").strip().lstrip("@").lower()
            if clean:
                session_file = get_session_file(clean)
        if session_file is not None and session_file.exists():
            session_file.unlink()
        self._username = None
        self._loader = instaloader.Instaloader(
            download_pictures=False,
            download_videos=True,
            download_video_thumbnails=False,
            download_geotags=False,
            download_comments=False,
            save_metadata=False,
            compress_json=False,
            quiet=True,
            max_connection_attempts=3,
        )

    def _save_session(self, username: str, session_file: Path | None = None) -> None:
        target_file = session_file or get_session_file(username)
        target_file.parent.mkdir(parents=True, exist_ok=True)
        self._loader.save_session_to_file(filename=str(target_file))
        with contextlib.suppress(OSError):
            os.chmod(target_file, 0o600)
        self._username = username

    def _load_profile(self, username: str) -> Any:
        try:
            profile = instaloader.Profile.from_username(self._loader.context, username)
        except ProfileNotExistsException as exc:
            profile = self._load_profile_via_usernameinfo(username, exc)
        except Exception as exc:
            self._translate_exception(exc)
        if profile.is_private and not profile.followed_by_viewer:
            raise PrivateProfileError(
                f"Profile '@{username}' is private and not followed by the current account."
            )
        return profile

    def _load_profile_via_usernameinfo(self, username: str, original_exc: Exception) -> Any:
        if not self._loader.context.is_logged_in:
            self._translate_exception(original_exc)
        try:
            payload = self._loader.context.get_iphone_json(
                f"api/v1/users/{username}/usernameinfo/",
                params={},
            )
            user_data = payload.get("user") if isinstance(payload, dict) else None
            pk = user_data.get("pk") if isinstance(user_data, dict) else None
            if not isinstance(pk, (int, str)):
                self._translate_exception(original_exc)
                raise original_exc
            return instaloader.Profile.from_id(self._loader.context, int(pk))
        except AdapterError:
            raise
        except Exception as exc:
            self._translate_exception(exc)

    def get_profile(self, username: str) -> ProfileInfo:
        profile = self._load_profile(username)
        return ProfileInfo(
            username=str(profile.username),
            full_name=str(profile.full_name or ""),
            profile_pic_url=str(profile.profile_pic_url) if profile.profile_pic_url else None,
            media_count=int(profile.mediacount or 0),
            is_private=bool(profile.is_private),
            followed_by_viewer=bool(profile.followed_by_viewer),
        )

    def iter_profile_media(
        self,
        username: str,
        sources: Iterable[Source],
    ) -> Iterator[MediaItem]:
        return self.iter_profile_videos(username, sources)

    def iter_profile_videos(
        self,
        username: str,
        sources: Iterable[Source],
    ) -> Iterator[MediaItem]:
        profile = self._load_profile(username)

        for source in sources:
            if source in (Source.STORIES, Source.HIGHLIGHTS) and not self.get_logged_in_user():
                raise LoginRequiredError(
                    f"Downloading {source.value} requires logging in first (`ynk login`)."
                )

            try:
                if source == Source.POSTS:
                    for post in self._iter_resilient(profile.get_posts()):
                        yield from self._extract_post_videos(post, Source.POSTS, profile.username)
                    if hasattr(profile, "get_igtv_posts"):
                        try:
                            for post in self._iter_resilient(profile.get_igtv_posts()):
                                yield from self._extract_post_videos(
                                    post, Source.POSTS, profile.username
                                )
                        except Exception as igtv_exc:
                            logger.debug("IGTV fetch skipped for %s: %s", username, igtv_exc)
                elif source == Source.REELS:
                    if hasattr(profile, "get_reels"):
                        for post in self._iter_resilient(profile.get_reels()):
                            yield from self._extract_post_videos(
                                post, Source.REELS, profile.username
                            )
                elif source == Source.TAGGED:
                    for post in self._iter_resilient(profile.get_tagged_posts()):
                        yield from self._extract_post_videos(post, Source.TAGGED, profile.username)
                elif source == Source.STORIES:
                    for story in self._loader.get_stories(userids=[profile.userid]):
                        for item in story.get_items():
                            if item.is_video and item.video_url:
                                yield MediaItem(
                                    shortcode=str(item.mediaid),
                                    slide=0,
                                    username=str(profile.username),
                                    source=Source.STORIES,
                                    video_url=str(item.video_url),
                                    thumbnail_url=str(item.url) if item.url else None,
                                    taken_at=item.date_utc.replace(tzinfo=timezone.utc),
                                    duration=None,
                                    caption="",
                                    post_url=f"https://www.instagram.com/stories/{profile.username}/{item.mediaid}/",
                                )
                elif source == Source.HIGHLIGHTS:
                    for highlight in self._loader.get_highlights(user=profile):
                        title = str(highlight.title or "highlight")
                        for item in highlight.get_items():
                            if item.is_video and item.video_url:
                                yield MediaItem(
                                    shortcode=str(item.mediaid),
                                    slide=0,
                                    username=str(profile.username),
                                    source=Source.HIGHLIGHTS,
                                    video_url=str(item.video_url),
                                    thumbnail_url=str(item.url) if item.url else None,
                                    taken_at=item.date_utc.replace(tzinfo=timezone.utc),
                                    duration=None,
                                    caption="",
                                    highlight_title=title,
                                    post_url=f"https://www.instagram.com/stories/highlights/{highlight.unique_id}/",
                                )
            except AdapterError:
                raise
            except Exception as exc:
                self._translate_exception(exc)

    def get_post_media(self, shortcode: str) -> list[MediaItem]:
        return self.get_post_videos(shortcode)

    def get_post_videos(self, shortcode: str) -> list[MediaItem]:
        try:
            post = instaloader.Post.from_shortcode(self._loader.context, shortcode)
        except Exception as exc:
            self._translate_exception(exc)
        source = Source.REELS if getattr(post, "product_type", "") == "clips" else Source.POSTS
        return list(self._extract_post_videos(post, source, str(post.owner_username)))

    def download_stream(
        self,
        url: str,
        dest_path: Path,
        on_progress: Callable[[int, int | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> int:
        return self.download_file(url, dest_path, on_progress, cancel_event=cancel_event)

    def download_file(
        self,
        url: str,
        dest_path: Path,
        on_progress: Callable[[int, int | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> int:
        try:
            with self._loader.context.get_anonymous_session() as session:
                response = session.get(url, stream=True, timeout=60)
                if response.status_code == 429:
                    raise RateLimitError("Instagram returned HTTP 429 (rate limited).")
                if response.status_code == 401:
                    raise LoginRequiredError("Instagram returned HTTP 401 (login required).")
                response.raise_for_status()
                total_header = response.headers.get("Content-Length")
                total_bytes = int(total_header) if total_header and total_header.isdigit() else None
                written = 0
                with dest_path.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=65536):
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        if chunk:
                            handle.write(chunk)
                            written += len(chunk)
                            if on_progress is not None:
                                on_progress(written, total_bytes)
                return written
        except AdapterError:
            raise
        except Exception as exc:
            self._translate_exception(exc)
            return 0

    def _extract_variants_and_dims(
        self, raw_node: Any
    ) -> tuple[int | None, int | None, list[VideoVariant]]:
        if not isinstance(raw_node, dict):
            return None, None, []
        dims = raw_node.get("dimensions")
        width = int(dims["width"]) if isinstance(dims, dict) and dims.get("width") else None
        height = int(dims["height"]) if isinstance(dims, dict) and dims.get("height") else None
        variants: list[VideoVariant] = []
        raw_versions = raw_node.get("video_versions")
        if isinstance(raw_versions, list):
            seen_urls: set[str] = set()
            for entry in raw_versions:
                if not isinstance(entry, dict) or not entry.get("url"):
                    continue
                url = str(entry["url"])
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                vw = int(entry["width"]) if entry.get("width") else None
                vh = int(entry["height"]) if entry.get("height") else None
                variants.append(VideoVariant(url=url, width=vw, height=vh))
                if width is None and vw is not None:
                    width = vw
                if height is None and vh is not None:
                    height = vh
        return width, height, variants

    def _extract_post_videos(
        self,
        post: Any,
        source: Source,
        username: str,
    ) -> Iterator[MediaItem]:
        shortcode = str(post.shortcode)
        taken_at = post.date_utc.replace(tzinfo=timezone.utc)
        caption = str(post.caption or "")
        likes = int(post.likes) if post.likes is not None else None
        raw_views = getattr(post, "video_view_count", None)
        views = int(raw_views) if raw_views is not None else None
        post_url = f"https://www.instagram.com/p/{shortcode}/"

        if post.typename == "GraphSidecar":
            for idx, node in enumerate(post.get_sidecar_nodes(), start=1):
                if node.is_video and node.video_url:
                    width, height, variants = self._extract_variants_and_dims(
                        getattr(node, "_node", None)
                    )
                    yield MediaItem(
                        shortcode=shortcode,
                        slide=idx,
                        username=username,
                        source=source,
                        video_url=str(node.video_url),
                        thumbnail_url=str(node.display_url) if node.display_url else None,
                        taken_at=taken_at,
                        duration=None,
                        caption=caption,
                        likes=likes,
                        views=views,
                        post_url=post_url,
                        is_carousel=True,
                        width=width,
                        height=height,
                        variants=variants,
                    )
        elif post.is_video and post.video_url:
            duration = float(post.video_duration) if post.video_duration is not None else None
            width, height, variants = self._extract_variants_and_dims(
                getattr(post, "_node", None)
            )
            yield MediaItem(
                shortcode=shortcode,
                slide=0,
                username=username,
                source=source,
                video_url=str(post.video_url),
                thumbnail_url=str(post.url) if post.url else None,
                taken_at=taken_at,
                duration=duration,
                caption=caption,
                likes=likes,
                views=views,
                post_url=post_url,
                is_carousel=False,
                width=width,
                height=height,
                variants=variants,
            )

    def _iter_resilient(self, iterator: Iterator[Any]) -> Iterator[Any]:
        retry_delays = (5.0, 10.0, 20.0, 30.0, 45.0)
        while True:
            attempt = 0
            while True:
                try:
                    item = next(iterator)
                    break
                except StopIteration:
                    return
                except Exception as exc:
                    if not self._is_transient_network_error(exc) or attempt >= len(retry_delays):
                        raise
                    delay = retry_delays[attempt]
                    attempt += 1
                    logger.warning(
                        "Transient pagination error (retry %d/%d in %.0fs): %s",
                        attempt,
                        len(retry_delays),
                        delay,
                        exc,
                    )
                    time.sleep(delay)
            yield item

    @staticmethod
    def _is_transient_network_error(exc: Exception) -> bool:
        if isinstance(
            exc,
            (
                TooManyRequestsException,
                LoginRequiredException,
                PrivateProfileNotFollowedException,
                ProfileNotExistsException,
                QueryReturnedNotFoundException,
            ),
        ):
            return False
        msg = str(exc).lower()
        blocked_tokens = ("429", "401", "login", "checkpoint", "please wait", "rate")
        if any(token in msg for token in blocked_tokens):
            return False
        return any(
            token in msg
            for token in (
                "nameresolutionerror",
                "failed to resolve",
                "nodename nor servname",
                "connection aborted",
                "connection reset",
                "timed out",
                "read timeout",
                "temporary failure in name resolution",
                "remote disconnected",
            )
        )

    def _translate_exception(self, exc: Exception) -> None:
        if isinstance(exc, TooManyRequestsException):
            raise RateLimitError(
                "Instagram is rate-limiting requests. Wait a few minutes or log in to continue."
            ) from exc
        if isinstance(exc, LoginRequiredException):
            raise LoginRequiredError(
                "Instagram requires login for this request. Run `ynk login <username>`."
            ) from exc
        if isinstance(exc, PrivateProfileNotFollowedException):
            raise PrivateProfileError("Profile is private and not followed.") from exc
        if isinstance(exc, (ProfileNotExistsException, QueryReturnedNotFoundException)):
            raise ProfileNotFoundError("Profile or post not found on Instagram.") from exc
        if isinstance(exc, (ConnectionException, InstaloaderException)):
            msg = str(exc).lower()
            if "429" in msg or "please wait" in msg or "rate" in msg:
                raise RateLimitError(
                    "Instagram is rate-limiting requests. Wait a few minutes or log in to continue."
                ) from exc
            if "401" in msg or "login" in msg or "checkpoint" in msg:
                raise LoginRequiredError(
                    "Instagram requires login or verification. Run `ynk login <username>`."
                ) from exc
            raise AdapterError(str(exc)) from exc
        raise AdapterError(str(exc)) from exc
