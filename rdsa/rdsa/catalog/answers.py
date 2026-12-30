"""The catalog as the web page reads it, from the server or from the files of the website."""
from __future__ import annotations

from .catalog import Catalog
from .files import Part


def part_json(part: Part) -> dict:
    specs = part.specifications
    return {
        "id": part.id,
        "type": part.type,
        "display_name": part.name,
        "description": part.description,
        "category": part.brand,
        # For the browser, which joins these parts with the user's own.
        "flange": part.flange,
        "flange_rpy": part.flange_rpy,
        "specifications": {
            "degrees_of_freedom": specs.axes,
            "payload_kg": specs.payload_kg,
            "reach_mm": specs.reach_mm,
            "weight_kg": specs.weight_kg,
            "repeatability_mm": specs.repeatability_mm,
            "collaborative": specs.collaborative,
        },
    }


def brands_json(catalog: Catalog) -> list[dict]:
    types: dict[str, set[str]] = {brand.id: set() for brand in catalog.brands}
    for part in catalog.parts:
        types[part.brand].add(part.type)
    return [{"id": brand.id, "display_name": brand.name, "website": brand.website,
             "types": sorted(types[brand.id])} for brand in catalog.brands]
