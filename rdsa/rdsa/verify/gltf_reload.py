"""Reopen a gltf_scene export with trimesh, a loader RDSA did not write (#261).

Optional: trimesh is in rdsa/requirements-sim.txt. Without it the check is not_run. Compared
with the sidecar: the pose of every link and named frame, the number of meshes and of nodes that
draw one, the bounds of the whole scene and the base colour of every drawn node.

trimesh names its own root frame ``world``; a node of the file with that name (a URDF's link
world) becomes ``world_1`` in its graph, so that name is looked up as well.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from rdsa.contracts.diagnostics import Check, Diagnostic

from .gltf_scene import POSITION_M, ROTATION, bounds_error, bounds_tolerance, pose_error

# glTF +Y up back to the model's +Z up.
DOWN = ((1.0, 0.0, 0.0), (0.0, 0.0, -1.0), (0.0, 1.0, 0.0))


def _problem(code: str, message: str, entity: str | None = None, **more) -> Diagnostic:
    return Diagnostic(code=code, message=message, entity=entity, category="artifact", **more)


def _model_pose(matrix) -> list[float]:
    m = [[float(matrix[r][c]) for c in range(4)] for r in range(4)]
    turned = [[sum(DOWN[r][k] * m[k][c] for k in range(3)) for c in range(4)] for r in range(3)]
    columns = [math.sqrt(sum(turned[r][c] ** 2 for r in range(3))) or 1.0 for c in range(3)]
    return [turned[0][3], turned[1][3], turned[2][3],
            *(turned[r][c] / columns[c] for r in range(3) for c in range(3))]


def _node(graph, name: str) -> str | None:
    if name != graph.base_frame and name in graph.nodes:
        return name
    renamed = f"{name}_1"
    return renamed if renamed in graph.nodes else None


def check(entry: Path, frames: dict) -> Check:
    try:
        import trimesh
    except ImportError:
        return Check(id="gltf_reload", status="not_run",
                     summary="trimesh is not installed: the scene was not reopened",
                     diagnostics=(Diagnostic(
                         code="RUNTIME_MISSING", entity="trimesh", category="environment",
                         message="the independent loader trimesh is not installed",
                         next_action="pip install -r rdsa/requirements-sim.txt"),))
    try:
        scene: Any = trimesh.load(str(entry), force="scene")
    except Exception as failure:  # what trimesh cannot read is a broken file for a viewer too
        return Check(id="gltf_reload", status="fail", diagnostics=(_problem(
            "GLTF_RELOAD_FAILED", f"trimesh cannot read the scene: {type(failure).__name__}: "
                                  f"{failure}", entry.name),))
    graph = scene.graph
    problems = []
    worst = 0.0
    for kind in ("links", "frames"):
        for name, item in frames.get(kind, {}).items():
            node = _node(graph, item["node"])
            if node is None:
                problems.append(_problem("GLTF_NODE_MISSING", f"{item['node']} is not in the "
                                         "reopened scene", name))
                continue
            matrix, _geometry = graph.get(node)
            position, rotation = pose_error(_model_pose(matrix), item["pose_m"])
            worst = max(worst, position)
            if position > POSITION_M or rotation > ROTATION:
                problems.append(_problem(
                    "GLTF_POSE_MISMATCH", f"{name} is {position:.3g} m and {rotation:.3g} away "
                    "from its pose in the reopened scene", name, observed=_model_pose(matrix),
                    expected=item["pose_m"], unit="m"))
    counts = frames.get("counts", {})
    drawn = list(graph.nodes_geometry)
    for key, observed in (("meshes", len(scene.geometry)), ("geometry_nodes", len(drawn))):
        if counts.get(key) != observed:
            problems.append(_problem("GLTF_COUNT_MISMATCH", f"trimesh finds {observed} {key}, "
                                     f"the sidecar says {counts.get(key)}", key,
                                     observed=observed, expected=counts.get(key)))
    expected: list[list[float]] | None = None
    for item in frames.get("geometry", []):
        low, high = item["bounds_m"]
        expected = [[min(a, b) for a, b in zip(expected[0], low, strict=True)],
                    [max(a, b) for a, b in zip(expected[1], high, strict=True)]] \
            if expected else [low, high]
        node = _node(graph, item["node"])
        if node is None:
            problems.append(_problem("GLTF_NODE_MISSING", f"{item['node']} is not in the "
                                     "reopened scene", item["node"]))
            continue
        geometry = scene.geometry[graph[node][1]]
        material = getattr(getattr(geometry, "visual", None), "material", None)
        factor = getattr(material, "baseColorFactor", None)
        if factor is not None:
            rgba = [float(v) / 255.0 for v in factor]
            if max(abs(a - b) for a, b in zip(rgba, item["rgba"], strict=True)) > 1.0 / 255:
                problems.append(_problem("GLTF_MATERIAL_MISMATCH", f"{item['node']} is "
                                         f"{rgba} in the reopened scene", item["node"],
                                         expected=item["rgba"]))
    error = 0.0
    if expected is not None:
        box = scene.bounds  # +Y up: model x, z, -y
        seen = [[float(box[0][0]), -float(box[1][2]), float(box[0][1])],
                [float(box[1][0]), -float(box[0][2]), float(box[1][1])]]
        error = bounds_error(seen, expected)
        if error > bounds_tolerance(expected):
            problems.append(_problem("GLTF_BOUNDS_MISMATCH", f"the reopened scene is {error:.3g}"
                                     " m off its bounds", entry.name, observed=seen,
                                     expected=expected, unit="m"))
    return Check(id="gltf_reload", status="fail" if problems else "pass",
                 diagnostics=tuple(problems[:20]),
                 summary=f"trimesh {trimesh.__version__}: {len(scene.geometry)} meshes, "
                         f"{len(drawn)} drawn nodes; largest pose difference {worst:.2g} m, "
                         f"bounds {error:.2g} m")
