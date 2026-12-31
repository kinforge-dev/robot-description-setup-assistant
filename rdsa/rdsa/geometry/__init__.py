"""Geometry ingestion (#293): read mesh files safely, measure them, and put them in their links.

decode reads STL, OBJ and COLLADA without a network or a 3D library; measure observes their box,
triangles and bodies; ingest builds the read-only asset inventory, applies units and up axes
exactly once, and maps world-space CAD meshes into link frames. docs/geometry-ingestion.md
explains the rules.
"""
from __future__ import annotations

from rdsa.geometry.decode import Decoded, decode
from rdsa.geometry.ingest import (
    Asset,
    AssetInventory,
    Binding,
    Normalization,
    inventory,
    link_points,
    normalize,
    placements,
    world_origin,
)
from rdsa.geometry.measure import Bounds, Measurement, measure

__all__ = ["Asset", "AssetInventory", "Binding", "Bounds", "Decoded", "Measurement",
           "Normalization", "decode", "inventory", "link_points", "measure", "normalize",
           "placements", "world_origin"]
