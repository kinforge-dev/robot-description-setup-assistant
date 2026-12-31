"""The catalog as the web page reads it, from the server or from the files of the website.

The models are the contract with frontend/src/api.ts, which test_answers.py keeps in step.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rdsa.packages import in_package, package_folder
from rdsa.sources import public, source_of

from .catalog import Catalog
from .files import Part

PartType = Literal["arm", "end_effector", "base"]


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SpecificationsOut(Answer):
    """Zero where the data sheet value is not known."""

    degrees_of_freedom: int
    payload_kg: float
    reach_mm: float
    weight_kg: float
    repeatability_mm: float
    collaborative: bool


class BadgeOut(Answer):
    """One result of a part on one profile (#324). Not vendor approval or certification."""

    profile: str  # such as ros2-jazzy
    label: str  # such as ROS 2 Jazzy
    status: Literal["pass", "fail", "unknown", "not_run", "stale", "claimed"]
    version: str  # the target version the result is for
    date: str | None = None
    scenario: str | None = None
    verifier: str | None = None
    evidence: str | None = None
    revision: str | None = None  # the component revision the result is for
    reason: str | None = None  # why it is stale, unknown, claimed or not run


class PartOut(Answer):
    id: str
    type: PartType
    display_name: str
    description: str
    category: str  # the brand
    flange: str  # for the browser, which joins these parts with the user's own
    flange_rpy: str
    tcp: str  # of a gripper: "x y z" in metres, or empty
    specifications: SpecificationsOut
    # Results per profile, only for parts that were tested (#324)
    compatibility: list[BadgeOut] = Field(default_factory=list)


class BrandOut(Answer):
    id: str
    display_name: str
    website: str
    types: list[PartType]  # what the brand has in the catalog


class SourceOut(Answer):
    """Where the files of a package come from, and their terms. Empty where it is not known."""

    package: str
    license: str  # as its package.xml says, such as BSD-3-Clause
    repository: str
    commit: str


class UrdfOut(Answer):
    urdf_xml: str  # empty if there is no model
    mesh_base: str
    revision: str  # names exactly this model
    error: str  # why there is no model


def part_json(part: Part, badges: list[dict] | None = None) -> dict:
    specs = part.specifications
    answer = PartOut(
        id=part.id,
        type=part.type,  # type: ignore[arg-type]  # the catalog checks the kind
        display_name=part.name,
        description=part.description,
        category=part.brand,
        flange=part.flange,
        flange_rpy=part.flange_rpy,
        tcp=part.tcp,
        specifications=SpecificationsOut(
            degrees_of_freedom=specs.axes,
            payload_kg=specs.payload_kg,
            reach_mm=specs.reach_mm,
            weight_kg=specs.weight_kg,
            repeatability_mm=specs.repeatability_mm,
            collaborative=specs.collaborative,
        ),
        compatibility=[BadgeOut(**b) for b in badges or []],
    ).model_dump(exclude_none=True)
    if not answer["compatibility"]:  # untested: the answer is as before #324
        del answer["compatibility"]
    return answer


def source_json(package: str) -> dict | None:
    """None if the package is not installed."""
    if package_folder(package) is None:
        return None
    description = in_package(package, "package.xml")
    license = ""
    if description:
        try:
            license = ", ".join(e.text.strip() for e in ET.parse(description).iter("license")
                                if e.text and e.text.strip())
        except ET.ParseError:
            pass
    source = source_of(package)
    return SourceOut(package=package, license=license,
                     repository=public(source.repository) if source else "",
                     commit=source.commit if source else "").model_dump()


def brands_json(catalog: Catalog) -> list[dict]:
    types: dict[str, set[str]] = {brand.id: set() for brand in catalog.brands}
    for part in catalog.parts:
        types[part.brand].add(part.type)
    return [BrandOut(id=brand.id, display_name=brand.name, website=brand.website,
                     types=sorted(types[brand.id])).model_dump()  # type: ignore[arg-type]
            for brand in catalog.brands]
