"""Search and filter the parts of all catalog files."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .files import Brand, CatalogError, Part, find_files, read_file

log = logging.getLogger("rdsa.catalog")


@dataclass
class Filter:
    """What to look for. None and "" mean that anything will do."""

    type: str | None = None
    category: str | None = None
    min_payload: float | None = None
    max_payload: float | None = None
    min_reach: float | None = None
    max_reach: float | None = None
    degrees_of_freedom: int | None = None
    collaborative_only: bool | None = None
    search_text: str = ""
    # "payload" or "reach": the largest first, the unknown last. Else the order of the catalog.
    sort_by: Literal["payload", "reach"] | None = None
    # A profile, such as ros2-jazzy, that the part passed on (#324). The catalog knows no
    # results: the server and the website apply it with the compatibility badges.
    verified_on: str | None = None

    def matches(self, part: Part) -> bool:
        specs = part.specifications
        return (
            self.type in (None, "", part.type)
            and self.category in (None, "", part.brand)
            and _within(specs.payload_kg, self.min_payload, self.max_payload)
            and _within(specs.reach_mm, self.min_reach, self.max_reach)
            and self.degrees_of_freedom in (None, specs.axes)
            and (specs.collaborative or not self.collaborative_only)
            and _found(self.search_text, part)
        )


def _within(value: float, low: float | None, high: float | None) -> bool:
    """A value that is not known (zero) is in no range."""
    if low is None and high is None:
        return True
    return value > 0 and (low is None or value >= low) and (high is None or value <= high)


def _plain(text: str) -> str:
    return "".join(c for c in text.lower() if c.isalnum())


def _found(search: str, part: Part) -> bool:
    """Only letters and digits count, so "m10ia" finds "M-10iA"."""
    text = "\n".join(map(_plain, (part.name, part.id, part.brand, part.description)))
    return all(_plain(word) in text for word in search.split())


KINDS = ("arm", "end_effector", "base")
SORTS = {"payload": "payload_kg", "reach": "reach_mm"}


def _natural(text: str) -> tuple:
    """So that UR3 comes before UR10: the numbers in a name count as numbers."""
    return tuple((0, int(word), "") if word.isdigit() else (1, 0, word)
                 for word in re.findall(r"\d+|\D+", text.casefold()))


class Catalog:
    def __init__(self, brands: list[Brand], parts: list[Part]) -> None:
        self.brands = brands
        names = {brand.id: brand.name for brand in brands}
        # Arms, grippers, bases; each by brand and model (#222). The website keeps this order.
        self.parts = sorted(parts, key=lambda part: (
            KINDS.index(part.type) if part.type in KINDS else len(KINDS),
            _natural(names.get(part.brand, part.brand)), _natural(part.name), part.id))
        self._by_id = {part.id: part for part in self.parts}
        # Listed by a catalog.yaml whose package is not installed: not shown, but an agent is
        # told that they exist and what to install (#241).
        self.unavailable: list[Part] = []

    @classmethod
    def installed(cls) -> Catalog:
        """Everything in the sourced ROS workspaces. A broken file does not hide the others."""
        return cls.from_files(find_files())

    @classmethod
    def from_files(cls, paths: list[Path]) -> Catalog:
        from ament_index_python.packages import get_packages_with_prefixes

        installed = get_packages_with_prefixes()
        brands: dict[str, Brand] = {}
        parts: dict[str, Part] = {}
        missing: dict[str, int] = {}
        absent: list[Part] = []
        for path in paths:
            try:
                new_brands, new_parts = read_file(path, package=path.parent.name)
            except CatalogError as error:
                log.error("Skipped a catalog file. %s", error)
                continue
            for brand in new_brands:
                brands.setdefault(brand.id, brand)
            for part in new_parts:
                if part.package not in installed:
                    missing[part.package] = missing.get(part.package, 0) + 1
                    absent.append(part)
                elif part.id in parts:
                    log.error("%s lists %s, which %s has already", path, part.id,
                              parts[part.id].package)
                else:
                    parts[part.id] = part
        for package, count in missing.items():
            log.warning("%s is not installed: %d of its models are not shown", package, count)
        used = {part.brand for part in parts.values()}
        catalog = cls([b for b in brands.values() if b.id in used], list(parts.values()))
        catalog.unavailable = [p for p in absent if p.id not in parts]
        return catalog

    def get(self, part_id: str) -> Part | None:
        return self._by_id.get(part_id)

    def find(self, wanted: Filter) -> list[Part]:
        found = [part for part in self.parts if wanted.matches(part)]
        field = SORTS.get(wanted.sort_by or "")
        if field:  # stable: equal values keep the order of the catalog
            found.sort(key=lambda part: -getattr(part.specifications, field))
        return found
