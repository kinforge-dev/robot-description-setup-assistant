"""Scenes of #263: two instances of one arm, a shared table and camera, stations, one cell URDF.

The arm is a synthetic two-joint URDF whose flange pose is written here in closed form, so the
expected world poses do not come from the code under test. RDSA_WRITE_CASES=1 writes the
example scene, the schema and frontend/src/__tests__/sceneCases.json, which keeps
frontend/src/scene.ts and cellUrdf.ts equal to this module.
"""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path

import pytest
from rdsa.contracts.scene import Scene, validate
from rdsa.export.kinematics import link_pose, quaternion, rpy_matrix
from rdsa.scene import (
    capabilities,
    cell_urdf,
    duplicate,
    inventory,
    targets,
    world_poses,
)

ROOT = Path(__file__).resolve().parents[2]
L1, L2, H = 0.4, 0.3, 0.1  # link lengths and the height of the first joint, m

# Shoulder about z at H, elbow about y after L1 along x, flange L2 further, and a finger that
# mimics the elbow. The flange of joints (a, b) is at
#   x = cos a (L1 + L2 cos b), y = sin a (L1 + L2 cos b), z = H - L2 sin b.
ARM = f"""<?xml version="1.0"?>
<robot name="demo_arm">
  <material name="grey"><color rgba="0.5 0.5 0.5 1"/></material>
  <link name="base_link"><visual><geometry><box size="0.1 0.1 0.1"/></geometry>
    <material name="grey"/></visual></link>
  <link name="upper"/>
  <link name="fore"/>
  <link name="tool0"/>
  <link name="finger"/>
  <joint name="shoulder" type="revolute"><parent link="base_link"/><child link="upper"/>
    <origin xyz="0 0 {H}" rpy="0 0 0"/><axis xyz="0 0 1"/>
    <limit lower="-3" upper="3" effort="1" velocity="1"/></joint>
  <joint name="elbow" type="revolute"><parent link="upper"/><child link="fore"/>
    <origin xyz="{L1} 0 0" rpy="0 0 0"/><axis xyz="0 1 0"/>
    <limit lower="-3" upper="3" effort="1" velocity="1"/></joint>
  <joint name="flange" type="fixed"><parent link="fore"/><child link="tool0"/>
    <origin xyz="{L2} 0 0" rpy="0 0 0"/></joint>
  <joint name="finger_joint" type="revolute"><parent link="fore"/><child link="finger"/>
    <origin xyz="0 0 0" rpy="0 0 0"/><axis xyz="0 1 0"/>
    <mimic joint="elbow" multiplier="1" offset="0"/>
    <limit lower="-3" upper="3" effort="1" velocity="1"/></joint>
  <transmission name="shoulder_trans"><joint name="shoulder"/></transmission>
</robot>
"""


def flange(a: float, b: float) -> tuple[float, float, float]:
    reach = L1 + L2 * math.cos(b)
    return (math.cos(a) * reach, math.sin(a) * reach, H - L2 * math.sin(b))


def t(x: float = 0.0, y: float = 0.0, z: float = 0.0, yaw: float = 0.0) -> dict:
    return {"translation_m": [x, y, z], "rpy_rad": [0.0, 0.0, yaw]}


ASSEMBLY = {"schema": "rdsa.assembly-spec", "version": "1.0", "instances": [
    {"id": "arm", "source": {"kind": "catalog", "part": "demo_arm"}, "transform": t()}]}


def robot(id_: str, parent: str, prefix: str, namespace: str, yaw: float = 0.0) -> dict:
    return {"kind": "robot", "id": id_, "parent": {"entity": parent, "frame": "top"},
            "transform": t(yaw=yaw), "assembly": ASSEMBLY, "prefix": prefix,
            "namespace": namespace}


TWO_ARMS = {
    "schema": "rdsa.scene", "version": "1.0", "id": "two_arm_cell",
    "units": {"length": "m", "angle": "rad"},
    "entities": [
        {"kind": "fixture", "id": "left_pedestal", "role": "pedestal", "parent": None,
         "transform": t(0.0, 0.6), "shape": {"type": "box", "size_m": [0.3, 0.3, 0.5]},
         "locked": True},
        {"kind": "fixture", "id": "right_pedestal", "role": "pedestal", "parent": None,
         "transform": t(0.0, -0.6), "shape": {"type": "box", "size_m": [0.3, 0.3, 0.5]},
         "locked": True},
        robot("left", "left_pedestal", "left_", "left"),
        robot("right", "right_pedestal", "right_", "right", yaw=math.pi),
        {"kind": "fixture", "id": "table", "role": "table", "parent": None,
         "transform": t(0.8, 0.0, 0.0, yaw=math.pi / 2),
         "shape": {"type": "box", "size_m": [1.2, 0.6, 0.75]},
         "frames": {"slot_1": t(0.2, 0.1)}},
        {"kind": "sensor", "id": "camera", "sensor": "camera", "extrinsics": "user_supplied",
         "parent": {"entity": "table", "frame": "top"},
         "transform": {"translation_m": [0.0, 0.0, 1.0], "rpy_rad": [math.pi, 0.0, 0.0]}},
        {"kind": "target", "id": "pick", "parent": {"entity": "table", "frame": "slot_1"},
         "transform": t(z=0.75)},
    ],
}


def scene(data: dict | None = None) -> Scene:
    found, diagnostics = validate(copy.deepcopy(data or TWO_ARMS))
    assert found is not None, [d.code for d in diagnostics]
    return found


def codes(data: dict) -> list[str]:
    return [d.code for d in validate(data)[1]]


def close(a, b, tol=1e-9) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b, strict=True))


def test_two_instances_of_one_arm_with_prefixes():
    cell = cell_urdf(scene(), {"left": ARM, "right": ARM})
    assert not cell.diagnostics
    assert cell.names["left"]["joints"]["shoulder"] == "left_shoulder"
    assert cell.names["right"]["links"]["tool0"] == "right_tool0"
    assert 'joint="left_elbow"' in cell.urdf and 'joint="right_elbow"' in cell.urdf  # mimics
    assert 'name="left_grey"' in cell.urdf and "<transmission" not in cell.urdf
    assert "left: its transmission elements stay in its own package" in cell.omitted
    # Each flange where the closed form puts it: pedestal top 0.5 m, right turned by pi.
    for q in ({}, {"left_shoulder": 0.7, "left_elbow": -0.4,
                   "right_shoulder": -1.1, "right_elbow": 0.9}):
        for side, (y, sign) in {"left": (0.6, 1), "right": (-0.6, -1)}.items():
            fx, fy, fz = flange(q.get(f"{side}_shoulder", 0.0), q.get(f"{side}_elbow", 0.0))
            got = link_pose(cell.urdf, f"{side}_tool0", q).xyz
            assert close(got, (sign * fx, y + sign * fy, 0.5 + fz)), (side, q, got)


def test_moving_one_instance_leaves_the_other():
    before = world_poses(scene())
    moved = copy.deepcopy(TWO_ARMS)
    moved["entities"][0]["transform"] = t(0.1, 0.7, 0.0, yaw=0.3)
    after = world_poses(scene(moved))
    for name in ("right", "right_pedestal", "right_pedestal_top", "table", "camera", "pick"):
        assert before[name] == after[name], name
    assert before["left"] != after["left"]


def test_shared_table_and_camera_have_one_parent_each():
    frames = {f.name: f for f in inventory(scene())}
    assert frames["camera"].parent == "table_top" and frames["table_top"].parent == "table"
    assert frames["table_top"].source == "derived"
    assert close(frames["camera"].xyz, (0.8, 0.0, 1.75))
    # The table is turned by pi/2, so its slot (0.2, 0.1) is at (-0.1, 0.2) from its origin.
    assert close(targets(scene())[0]["xyz"], (0.7, 0.2, 0.75))
    names = [f.name for f in inventory(scene())]
    assert len(names) == len(set(names))


@pytest.mark.parametrize(("change", "code"), [
    (lambda d: d["entities"][5]["parent"].update(frame="lens"), "SCENE_MISSING_FRAME"),
    (lambda d: d["entities"][5]["parent"].update(entity="shelf"), "SCENE_UNKNOWN_PARENT"),
    (lambda d: d["entities"][3].update(namespace="left"), "SCENE_DUPLICATE_NAMESPACE"),
    (lambda d: d["entities"][3].update(prefix="left_"), "SCENE_DUPLICATE_PREFIX"),
    (lambda d: d["entities"][4].update(parent={"entity": "camera", "frame": "origin"}),
     "SCENE_CYCLE"),
    (lambda d: d["entities"][6].update(id="camera"), "SCENE_DUPLICATE_ID"),
    (lambda d: d["units"].update(length="mm"), "SCENE_INVALID_UNIT"),
    (lambda d: d["entities"][5].update(parent={"entity": "left", "frame": "tool0"}),
     "SCENE_MOVING_PARENT"),
    (lambda d: d["entities"][4].pop("shape"), "SCENE_FIXTURE_GEOMETRY"),
    (lambda d: d["entities"][4]["frames"].update(top=t()), "SCENE_INVALID_FRAME"),
    (lambda d: d["entities"][5]["transform"].update(translation_m=[0, 0, float("nan")]),
     "SCENE_NOT_FINITE"),
    (lambda d: d.update(version="2.0"), "SCENE_UNSUPPORTED_VERSION"),
])
def test_invalid_scenes_are_refused(change, code):
    data = copy.deepcopy(TWO_ARMS)
    change(data)
    found, diagnostics = validate(data)
    assert found is None
    assert code in [d.code for d in diagnostics]
    assert all(d.category == "input" for d in diagnostics)


def test_a_private_mesh_that_is_not_here_is_missing():
    data = copy.deepcopy(TWO_ARMS)
    data["entities"][4].pop("shape")
    data["entities"][4]["mesh"] = {"file": "table.stl", "sha256": "a" * 64, "scale_to_m": 0.001}
    data["entities"][4]["frames"] = {}
    data["entities"][6]["parent"] = {"entity": "table", "frame": "origin"}
    data["entities"][5]["parent"] = {"entity": "table", "frame": "origin"}
    assert validate(data)[0] is not None  # without a list of meshes, not checked
    found, diagnostics = validate(data, available=set())
    assert found is None and diagnostics[0].code == "SCENE_FIXTURE_MISSING"
    assert diagnostics[0].entity == "table"
    assert validate(data, available={"a" * 64})[0] is not None
    cell = cell_urdf(scene(data), {})
    assert 'filename="package://rdsa_cell/meshes/aaaaaaaaaaaa/table.stl"' in cell.urdf
    assert 'scale="0.001 0.001 0.001"' in cell.urdf


def test_unknown_extrinsics_warn_and_overlapping_prefixes_warn():
    data = copy.deepcopy(TWO_ARMS)
    data["entities"][5]["extrinsics"] = "unknown"
    data["entities"][3]["prefix"] = "left_b_"
    found, diagnostics = validate(data)
    assert found is not None
    assert {d.code: d.severity for d in diagnostics} == {
        "SCENE_EXTRINSICS_UNKNOWN": "warning", "SCENE_PREFIX_OVERLAP": "warning"}


def test_a_name_collision_is_reported():
    data = copy.deepcopy(TWO_ARMS)
    data["entities"][6]["id"] = "left_upper"  # the left arm's prefixed link
    cell = cell_urdf(scene(data), {"left": ARM, "right": ARM})
    assert [d.code for d in cell.diagnostics] == ["SCENE_NAME_COLLISION"]


def test_round_trip_keeps_the_scene_and_both_tcps():
    first = scene()
    again = scene(json.loads(json.dumps(first.dump())))
    assert again == first
    q = {"left_shoulder": 0.25, "left_elbow": 0.5, "right_shoulder": 1.0, "right_elbow": -0.5}
    a = cell_urdf(first, {"left": ARM, "right": ARM}).urdf
    b = cell_urdf(again, {"left": ARM, "right": ARM}).urdf
    assert a == b
    for side in ("left", "right"):
        for pose in ({}, q):
            assert close(link_pose(a, f"{side}_tool0", pose).xyz,
                         link_pose(b, f"{side}_tool0", pose).xyz, 0)


def test_a_single_arm_recipe_stays_compatible():
    data = {"schema": "rdsa.scene", "version": "1.0", "id": "one", "units":
            {"length": "m", "angle": "rad"}, "entities": [
                {"kind": "robot", "id": "robot", "parent": None, "transform": t(),
                 "assembly": ASSEMBLY, "prefix": "", "namespace": "robot"}]}
    cell = cell_urdf(scene(data), {"robot": ARM})
    assert not cell.diagnostics
    assert cell.names["robot"]["links"]["tool0"] == "tool0"
    for q in ({}, {"shoulder": -0.6, "elbow": 1.2}):
        assert close(link_pose(cell.urdf, "tool0", q).xyz, link_pose(ARM, "tool0", q).xyz)
        assert close(link_pose(cell.urdf, "tool0", q).xyz, flange(q.get("shoulder", 0),
                                                                  q.get("elbow", 0)))


def test_targets_say_what_they_hold():
    found = {c["target"]: c for c in capabilities(scene())}
    assert found["cell_urdf"]["holds"] == "whole_cell"
    assert found["ros2_description"]["holds"] == "per_robot"
    assert found["sdf"]["holds"] == "unsupported" and found["sdf"]["robots"] == []
    assert "sensor behaviour and plugins of camera" in found["cell_urdf"]["omits"]


STATION = {
    "schema": "rdsa.scene", "version": "1.0", "id": "palletizing",
    "units": {"length": "m", "angle": "rad"},
    "entities": [
        {"kind": "group", "id": "station_a", "parent": None, "transform": t()},
        {"kind": "fixture", "id": "station_a_conveyor", "role": "conveyor",
         "parent": {"entity": "station_a", "frame": "origin"}, "transform": t(1.0),
         "shape": {"type": "box", "size_m": [2.0, 0.5, 0.8]}},
        {"kind": "sensor", "id": "station_a_camera", "sensor": "camera",
         "extrinsics": "measured", "parent": {"entity": "station_a_conveyor", "frame": "top"},
         "transform": t(z=0.6)},
        {"kind": "target", "id": "station_a_pick",
         "parent": {"entity": "station_a_conveyor", "frame": "top"}, "transform": t(0.5)},
        {"kind": "fixture", "id": "station_a_pedestal", "role": "pedestal",
         "parent": {"entity": "station_a", "frame": "origin"}, "transform": t(0.0, 0.8),
         "shape": {"type": "cylinder", "radius_m": 0.2, "height_m": 0.4}, "locked": True},
        robot("station_a_arm", "station_a_pedestal", "station_a_", "station_a"),
    ],
}


def test_duplicating_a_station_gives_independent_names():
    first = scene(STATION)
    both = duplicate(first, "station_a", "station_b", first.entities[0].transform.model_copy(
        update={"translation_m": (0.0, 3.0, 0.0)}))
    assert not [d for d in validate(both.dump())[1] if d.severity == "error"]
    ids = [e.id for e in both.entities]
    assert ids[6:] == ["station_b", "station_b_conveyor", "station_b_camera", "station_b_pick",
                       "station_b_pedestal", "station_b_arm"]
    copy_arm = both.entities[-1]
    assert (copy_arm.prefix, copy_arm.namespace) == ("station_b_", "station_b")
    cell = cell_urdf(both, {"station_a_arm": ARM, "station_b_arm": ARM})
    assert not cell.diagnostics
    names = [f.name for f in inventory(both)]
    assert len(names) == len(set(names))
    # Moving one conveyor moves its camera and pick once; the other station stays.
    before = world_poses(both)
    data = both.dump()
    data["entities"][7]["transform"] = t(1.25)
    after = world_poses(scene(data))
    for name in ("station_b_camera", "station_b_pick"):
        assert close(after[name][1], (before[name][1][0] + 0.25, *before[name][1][1:]))
    for name in ("station_a_conveyor", "station_a_camera", "station_a_pick", "station_b_arm"):
        assert after[name] == before[name]


def test_examples_schema_and_cases_are_current():
    from rdsa.contracts.scene import Scene as SceneModel

    schema = SceneModel.model_json_schema(by_alias=True)
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema",
              "$id": "https://github.com/sshaizkhan/robot-description-setup-assistant/schemas/"
                     "scene-1.schema.json", **schema}
    cases = []
    for name, data, robots in (("two_arms", TWO_ARMS, {"left": ARM, "right": ARM}),
                               ("station", STATION, {"station_a_arm": ARM})):
        found = scene(data)
        cell = cell_urdf(found, robots)
        cases.append({
            "name": name, "scene": found.dump(), "robots": robots,
            "frames": [_rounded(f.dump()) for f in inventory(found)],
            "links": sorted(link.split('"')[1] for link in cell.urdf.split("<link ")[1:]),
            "tool_poses": {f"{r}_tool0" if r != "station_a_arm" else "station_a_tool0":
                           [round(v, 9) for v in link_pose(
                               cell.urdf, f"{r}_tool0" if r != "station_a_arm"
                               else "station_a_tool0", {}).xyz]
                           for r in robots},
            "omitted": cell.omitted,
            "capabilities": capabilities(found)})
    refused = []
    for i, (change, code) in enumerate(_REFUSALS):
        data = copy.deepcopy(TWO_ARMS)
        change(data)
        refused.append({"name": f"refused_{i}", "scene": data, "codes": codes(data),
                        "expect": code})
    station = scene(STATION)
    duplicated = duplicate(station, "station_a", "station_b", station.entities[0].transform
                           .model_copy(update={"translation_m": (0.0, 3.0, 0.0)}))
    files = {
        ROOT / "schemas" / "scene-1.schema.json": json.dumps(schema, indent=2) + "\n",
        ROOT / "schemas" / "examples" / "scene" / "two-arm-cell.json":
            json.dumps(scene().dump(), indent=2) + "\n",
        ROOT / "schemas" / "examples" / "scene" / "palletizing-station.json":
            json.dumps(station.dump(), indent=2) + "\n",
        ROOT / "frontend" / "src" / "__tests__" / "sceneCases.json": json.dumps({
            "arm": ARM, "cases": cases, "refused": refused,
            "duplicate": {"scene": station.dump(), "group": "station_a", "new": "station_b",
                          "result": duplicated.dump()}}, indent=2) + "\n",
    }
    for path, text in files.items():
        if os.environ.get("RDSA_WRITE_CASES"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        assert path.read_text(encoding="utf-8") == text, (
            f"run RDSA_WRITE_CASES=1 pytest {Path(__file__).name} to write {path.name}")


_REFUSALS = [
    (lambda d: d["entities"][5]["parent"].update(frame="lens"), "SCENE_MISSING_FRAME"),
    (lambda d: d["entities"][3].update(namespace="left"), "SCENE_DUPLICATE_NAMESPACE"),
    (lambda d: d["entities"][3].update(prefix="left_"), "SCENE_DUPLICATE_PREFIX"),
    (lambda d: d["entities"][4].update(parent={"entity": "camera", "frame": "origin"}),
     "SCENE_CYCLE"),
    (lambda d: d["units"].update(length="mm"), "SCENE_INVALID_UNIT"),
    (lambda d: d["entities"][5].update(parent={"entity": "left", "frame": "tool0"}),
     "SCENE_MOVING_PARENT"),
]


def _rounded(value):
    if isinstance(value, float):
        return round(value, 9) + 0.0
    if isinstance(value, list):
        return [_rounded(v) for v in value]
    if isinstance(value, dict):
        return {k: _rounded(v) for k, v in value.items()}
    return value


def test_rotation_helpers_agree_with_kinematics():
    m = rpy_matrix(0.1, -0.2, 0.3)
    from rdsa.contracts.spec import quaternion as q_of_rpy

    assert close(quaternion(m), q_of_rpy((0.1, -0.2, 0.3)), 1e-12)


def test_the_service_and_mcp_tool_compose_a_scene(monkeypatch):
    from types import SimpleNamespace

    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.mcp.tools import TOOLS, Context, SceneInput
    from rdsa.service import Service

    class Catalog:
        parts: list = []

        def get(self, _part_id):
            return None

    service = Service(Catalog())  # type: ignore[arg-type]
    asked = []

    def resolve(spec):
        asked.append(spec.instances[0].source.part)
        return None, SimpleNamespace(urdf=ARM, revision="sha256:demo")

    monkeypatch.setattr(service, "resolve", resolve)
    context = Context(load_catalog=Catalog, _service=service)
    answer = TOOLS["compose_scene"].run(context, SceneInput(scene=TWO_ARMS, include_urdf=True))
    assert answer.status == "ok", answer.diagnostics
    assert asked == ["demo_arm", "demo_arm"]
    assert answer.result.model_revisions == {"left": "sha256:demo", "right": "sha256:demo"}
    assert "whole cell in cell_urdf" in answer.summary
    assert 'name="right_tool0"' in answer.result.urdf
    bad = copy.deepcopy(TWO_ARMS)
    bad["entities"][3]["namespace"] = "left"
    with pytest.raises(DiagnosticError, match="SCENE_DUPLICATE_NAMESPACE"):
        service.compose_scene(bad)
