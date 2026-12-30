"""The catalog as the web page reads it, from the server or from the files of the website.

The models are the contract with frontend/src/api.ts, which test_answers.py keeps in step.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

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


class PartOut(Answer):
    id: str
    type: PartType
    display_name: str
    description: str
    category: str  # the brand
    flange: str  # for the browser, which joins these parts with the user's own
    flange_rpy: str
    specifications: SpecificationsOut


class BrandOut(Answer):
    id: str
    display_name: str
    website: str
    types: list[PartType]  # what the brand has in the catalog


class UrdfOut(Answer):
    urdf_xml: str  # empty if there is no model
    mesh_base: str
    revision: str  # names exactly this model
    error: str  # why there is no model


def part_json(part: Part) -> dict:
    specs = part.specifications
    return PartOut(
        id=part.id,
        type=part.type,  # type: ignore[arg-type]  # the catalog checks the kind
        display_name=part.name,
        description=part.description,
        category=part.brand,
        flange=part.flange,
        flange_rpy=part.flange_rpy,
        specifications=SpecificationsOut(
            degrees_of_freedom=specs.axes,
            payload_kg=specs.payload_kg,
            reach_mm=specs.reach_mm,
            weight_kg=specs.weight_kg,
            repeatability_mm=specs.repeatability_mm,
            collaborative=specs.collaborative,
        ),
    ).model_dump()


def brands_json(catalog: Catalog) -> list[dict]:
    types: dict[str, set[str]] = {brand.id: set() for brand in catalog.brands}
    for part in catalog.parts:
        types[part.brand].add(part.type)
    return [BrandOut(id=brand.id, display_name=brand.name, website=brand.website,
                     types=sorted(types[brand.id])).model_dump()  # type: ignore[arg-type]
            for brand in catalog.brands]
