"""Releases and constraints of components (#320).

A release is MAJOR.MINOR.PATCH with an optional -prerelease, as in semantic versioning. A
constraint is ``*``, an exact release (``1.2.0`` or ``=1.2.0``), a caret or tilde range
(``^1.2``, ``~1.2.3``) or comparators joined by commas (``>=1.0.0,<2.0.0``). A prerelease is
chosen only when a constraint names one exactly. Catalog parts have no releases: they are
``unversioned`` and take only ``*``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import total_ordering

UNVERSIONED = "unversioned"
RELEASE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?$")
PARTIAL = re.compile(r"^(0|[1-9]\d*)(?:\.(0|[1-9]\d*))?(?:\.(0|[1-9]\d*))?$")
COMPARATOR = re.compile(r"^(>=|<=|>|<|=)?\s*(\S+)$")


@total_ordering
@dataclass(frozen=True)
class Release:
    major: int
    minor: int
    patch: int
    pre: str = ""

    @classmethod
    def parse(cls, text: str) -> Release:
        found = RELEASE.fullmatch(text.strip())
        if not found:
            raise ValueError(f"{text!r} is not a release such as 1.2.0")
        return cls(int(found[1]), int(found[2]), int(found[3]), found[4] or "")

    def _key(self) -> tuple:
        # A prerelease sorts before its release; its parts compare as numbers or text.
        pre = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in self.pre.split("."))
        return (self.major, self.minor, self.patch, 0 if self.pre else 1, pre if self.pre else ())

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Release):
            return NotImplemented
        return self._key() < other._key()

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}" + (f"-{self.pre}" if self.pre else "")


def _partial(text: str) -> tuple[int, int | None, int | None]:
    found = PARTIAL.fullmatch(text)
    if not found:
        raise ValueError(f"{text!r} is not a release such as 1, 1.2 or 1.2.0")
    return int(found[1]), (int(found[2]) if found[2] is not None else None), \
        (int(found[3]) if found[3] is not None else None)


@dataclass(frozen=True)
class Constraint:
    text: str
    bounds: tuple[tuple[str, Release], ...]  # (operator, release); empty means any
    exact_pre: Release | None = None

    @classmethod
    def parse(cls, text: str) -> Constraint:
        text = (text or "*").strip()
        if text in ("*", ""):
            return cls("*", ())
        if text.startswith(("^", "~")):
            major, minor, patch = _partial(text[1:])
            low = Release(major, minor or 0, patch or 0)
            if text[0] == "^":
                if major > 0 or minor is None:
                    high = Release(major + 1, 0, 0)
                elif minor > 0 or patch is None:
                    high = Release(0, minor + 1, 0)
                else:
                    high = Release(0, 0, (patch or 0) + 1)
            else:
                high = Release(major, (minor or 0) + 1, 0) if minor is not None \
                    else Release(major + 1, 0, 0)
            return cls(text, ((">=", low), ("<", high)))
        bounds = []
        exact_pre = None
        for piece in text.split(","):
            found = COMPARATOR.fullmatch(piece.strip())
            if not found:
                raise ValueError(f"{piece!r} is not a comparator such as >=1.0.0")
            operator, release = found[1] or "=", Release.parse(found[2])
            if operator == "=" and release.pre:
                exact_pre = release
            bounds.append((operator, release))
        return cls(text, tuple(bounds), exact_pre)

    def allows(self, release: str) -> bool:
        if release == UNVERSIONED:
            return not self.bounds
        try:
            found = Release.parse(release)
        except ValueError:
            return False
        if found.pre and found != self.exact_pre:
            return False
        for operator, bound in self.bounds:
            ok = {">=": found >= bound, "<=": found <= bound, ">": found > bound,
                  "<": found < bound, "=": found == bound}[operator]
            if not ok:
                return False
        return True

    def __str__(self) -> str:
        return self.text


def newest_first(releases: list[str]) -> list[str]:
    """Releases, newest first; unversioned last. Unreadable ones are left out."""
    good = []
    for release in releases:
        if release == UNVERSIONED:
            continue
        try:
            good.append(Release.parse(release))
        except ValueError:
            continue
    ordered = [str(r) for r in sorted(good, reverse=True)]
    return ordered + ([UNVERSIONED] if UNVERSIONED in releases else [])
