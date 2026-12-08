from __future__ import annotations

import pytest

from ynk.core.models import Target
from ynk.core.resolver import ResolveError, resolve_many, resolve_one


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("natgeo", Target(kind="profile", value="natgeo")),
        ("@natgeo", Target(kind="profile", value="natgeo")),
        ("NatGeo", Target(kind="profile", value="natgeo")),
        ("https://www.instagram.com/natgeo/", Target(kind="profile", value="natgeo")),
        ("instagram.com/natgeo?igsh=abc123", Target(kind="profile", value="natgeo")),
        ("/natgeo/reels/", Target(kind="profile", value="natgeo")),
        ("https://www.instagram.com/p/C8abcDEF123/", Target(kind="post", value="C8abcDEF123")),
        ("/reel/C8abcDEF123/", Target(kind="post", value="C8abcDEF123")),
        ("/reels/C8abcDEF123/", Target(kind="post", value="C8abcDEF123")),
        ("/tv/C8abcDEF123/", Target(kind="post", value="C8abcDEF123")),
        (
            "https://instagram.com/natgeo/reel/C8abcDEF123/",
            Target(kind="post", value="C8abcDEF123"),
        ),
    ],
)
def test_resolve_one_valid(raw: str, expected: Target) -> None:
    assert resolve_one(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "https://example.com/natgeo/",
        "https://www.instagram.com/",
        "https://www.instagram.com/explore/",
        "https://www.instagram.com/p/",
        "https://www.instagram.com/p/ab/",
        "..badname",
        "bad..name",
        "bad name",
        "not/a/valid/thing",
    ],
)
def test_resolve_one_invalid(raw: str) -> None:
    with pytest.raises(ResolveError):
        resolve_one(raw)


def test_resolve_many_separators_and_dedup() -> None:
    raw = "natgeo, @nasa\nhttps://www.instagram.com/p/C8abcDEF123/ natgeo"
    result = resolve_many(raw)
    assert result == [
        Target(kind="profile", value="natgeo"),
        Target(kind="profile", value="nasa"),
        Target(kind="post", value="C8abcDEF123"),
    ]


def test_resolve_many_empty_raises() -> None:
    with pytest.raises(ResolveError):
        resolve_many("   , \n ")
