"""AssemblySpec and the assembly.json v1 adapter (#234). Needs no ROS.

The cases are also written to frontend/src/__tests__/specCases.json (RDSA_WRITE_CASES=1),
which frontend/src/__tests__/assemblySpec.test.ts reads, so the browser maps the same way.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

import pytest
from rdsa.assembly import Assembly
from rdsa.catalog import Catalog, read_file
from rdsa.contracts import manifest_v1, spec
from rdsa.contracts.manifest_v1 import (
    import_manifest_v1,
    manifest_parts_v1,
    transform_from_v1,
    v1_from_transform,
)
from rdsa.contracts.spec import AssemblySpec, Transform, validate

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "frontend" / "src" / "__tests__" / "specCases.json"
SCHEMA_FILE = ROOT / "schemas" / "assembly-spec-1.schema.json"


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return Catalog(*read_file(ROOT / "rdsa_parts" / "catalog.yaml", "rdsa_parts"))


def ident(x=0.0, y=0.0, z=0.0, roll=0.0, pitch=0.0, yaw=0.0) -> dict:
    return {"translation_m": [x, y, z], "rpy_rad": [roll, pitch, yaw]}


# The request of the first acceptance conversation (#225): an arm on the 600 mm pedestal,
# moved 100 mm and turned 90 degrees on it, and a gripper on its flange.
REQUEST = {
    "schema": "rdsa.assembly-spec",
    "version": "1.0",
    "id": "ur10e_cell",
    "instances": [
        {"id": "pedestal", "source": {"kind": "catalog", "part": "pedestal_large"},
         "transform": ident()},
        {"id": "arm", "source": {"kind": "catalog", "part": "ur10e"},
         "parent": {"instance": "pedestal", "frame": "flange"},
         "transform": ident(x=0.1, yaw=math.pi / 2)},
        {"id": "gripper", "source": {"kind": "catalog", "part": "robotiq_2f85"},
         "parent": {"instance": "arm", "frame": "flange"}, "transform": ident()},
    ],
    "task": {"min_rated_payload_kg": 10, "min_reach_mm": 1300},
    "outputs": [{"profile": "ros2_description", "options": {"ros_distro": "jazzy"}},
                {"profile": "urdf_bundle"}],
}


def with_instances(*changes: tuple[int, dict]) -> dict:
    data = json.loads(json.dumps(REQUEST))
    for index, change in changes:
        data["instances"][index].update(change)
    return data


INVALID = {
    "duplicate id": (with_instances((2, {"id": "arm"})),
                     [["SPEC_DUPLICATE_INSTANCE", "instances[2].id"]]),
    "cycle": (with_instances((0, {"parent": {"instance": "gripper", "frame": "mount"}})),
              [["SPEC_CYCLE", "instances[0].parent"]]),
    "unknown parent": (with_instances((1, {"parent": {"instance": "table", "frame": "flange"}})),
                       [["SPEC_UNKNOWN_PARENT", "instances[1].parent.instance"]]),
    "missing parent frame": (
        with_instances((2, {"parent": {"instance": "arm", "frame": "wrist_cam"}})),
        [["SPEC_MISSING_FRAME", "instances[2].parent.frame"]]),
    "unsupported major version": ({**REQUEST, "version": "2.0"},
                                  [["SPEC_UNSUPPORTED_VERSION", "version"]]),
    "no transform": (with_instances((1, {"transform": None})),
                     [["SPEC_INVALID_FIELD", "instances[1].transform"]]),
    "transform left out": ({**REQUEST, "instances": [
        {k: v for k, v in REQUEST["instances"][0].items() if k != "transform"}]},
        [["SPEC_MISSING_FIELD", "instances[0].transform"]]),
    "no rotation": (with_instances((1, {"transform": {"translation_m": [0, 0, 0]}})),
                    [["SPEC_INVALID_FIELD", "instances[1].transform"]]),
    "conflicting rotation": (
        with_instances((1, {"transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 1],
                                          "quaternion_xyzw": [0, 0, 0, 1]}})),
        [["SPEC_CONFLICTING_ROTATION", "instances[1].transform"]]),
    "millimetres in metres": (
        with_instances((1, {"transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0],
                                          "offset_mm": [100, 0, 0]}})),
        [["SPEC_UNKNOWN_FIELD", "instances[1].transform.offset_mm"]]),
    "bad id": (with_instances((1, {"id": "Arm 1"})), [["SPEC_INVALID_FIELD", "instances[1].id"]]),
    "unknown source kind": (with_instances((1, {"source": {"kind": "web", "part": "x"}})),
                            [["SPEC_INVALID_FIELD", "instances[1].source"]]),
}
# Not finite: JSON has no NaN, so only Python and JSON5-style inputs can give one.
NOT_FINITE = with_instances((1, {"transform": ident(x=float("nan"))}))

# The four paths of #233, as each writes assembly.json.
PACKAGES = {"ur_description": {"repository": "https://github.com/UniversalRobots/"
                               "Universal_Robots_ROS2_Description", "commit": "a" * 40,
                               "license": "BSD-3-Clause"},
            "robotiq_description": {"repository": "https://github.com/PickNikRobotics/"
                                    "ros2_robotiq_gripper", "commit": "b" * 40,
                                    "license": "BSD-3-Clause"},
            "rdsa_parts": None}


def catalog_part(kind, part_id, name, package, turn=0, offset=(0, 0, 0, 0, 0)) -> dict:
    return {"type": kind, "id": part_id, "name": name, "custom": False, "package": package,
            "xacro": "urdf/x.xacro", "macro": "x", "args": {}, "turn_degrees": turn,
            "offset": list(offset)}


MANIFESTS = {
    "catalog": {
        "version": 1, "id": "ur10e_robotiq_2f85_pedestal_large",
        "title": "UR10e with Robotiq 2F-85 on Pedestal (Large)", "revision": "06935595781fa444",
        "parts": [catalog_part("base", "pedestal_large", "Pedestal (Large)", "rdsa_parts"),
                  catalog_part("arm", "ur10e", "UR10e", "ur_description"),
                  catalog_part("end_effector", "robotiq_2f85", "Robotiq 2F-85",
                               "robotiq_description")],
        "packages": PACKAGES,
        "checks": {"one_tree_from_world": True, "all_meshes_exist": True,
                   "unchecked_meshes": [], "links": 30, "joints": 29, "meshes": 20}},
    # The website turns a package itself: no xacro ran, so the revision is null.
    "turned": {
        "version": 1, "id": "ur10e_robotiq_2f85_pedestal_large", "title": "t", "revision": None,
        "parts": [catalog_part("base", "pedestal_large", "Pedestal (Large)", "rdsa_parts"),
                  catalog_part("arm", "ur10e", "UR10e", "ur_description", turn=90,
                               offset=(100, 0, 0, 0, 0)),
                  catalog_part("end_effector", "robotiq_2f85", "Robotiq 2F-85",
                               "robotiq_description", turn=-45, offset=(0, 0, 5, 180, -30))],
        "packages": PACKAGES, "checks": {"links": 32, "joints": 31}},
    # The browser joins a part of the user's own: catalog parts without package, sources null.
    "mixed": {
        "version": 1, "id": "ur10e_my_gripper", "title": "m", "revision": None,
        "parts": [{"type": "arm", "id": "ur10e", "name": "UR10e", "custom": False,
                   "turn_degrees": 0, "offset": [0, 0, 0, 0, 0]},
                  {"type": "end_effector", "id": "my_gripper", "name": "My gripper",
                   "custom": True, "turn_degrees": 30, "offset": [0, 0, 10, 0, 0]}],
        "packages": {"ur_description": None},
        "checks": {"one_tree_from_world": True, "all_meshes_exist": None,
                   "unchecked_meshes": ["package://ur_description/meshes/ur10e/visual/a.dae"]}},
    "custom only": {
        "version": 1, "id": "my_arm", "title": "c", "revision": None,
        "parts": [{"type": "arm", "id": "my_arm", "name": "My arm", "custom": True,
                   "turn_degrees": 0, "offset": [0, 0, 0, 0, 0]}],
        "packages": {}, "checks": {"one_tree_from_world": True, "all_meshes_exist": True}},
    # A program wrote the parts without a placement: not taken for zero.
    "placement left out": {
        "version": 1, "id": "ur10e", "title": "u", "revision": None,
        "parts": [{"type": "arm", "id": "ur10e", "name": "UR10e", "custom": False,
                   "package": "ur_description", "turn_degrees": 15}],
        "packages": PACKAGES},
    "version 2": {"version": 2, "parts": []},
    "upside down": {
        "version": 1, "id": "x", "revision": None, "packages": {},
        "parts": [catalog_part("arm", "ur10e", "UR10e", "ur_description"),
                  catalog_part("base", "pedestal_large", "P", "rdsa_parts")]},
}
# turn_degrees and offset of v1, and the same in metres and radians.
MAPPINGS = [
    (90, [100, 0, 0, 0, 0]),
    (-180, [0, 0, 0, 180, -180]),
    (45, [1.5, -2, 300, 45, -30]),
    (179.5, [-10_000, 10_000, 0.001, -179.999, 90]),
]


def codes(diagnostics) -> list[list[str]]:
    return [[d.code, d.path] for d in diagnostics]


# The first failing case: units and the turn are converted once, and only once. ------------


def test_100_mm_and_90_degrees_become_metres_and_radians_once():
    transform = transform_from_v1(90, [100, 0, 0, 0, 0])
    assert transform.translation_m == (0.1, 0.0, 0.0)
    assert transform.rpy_rad == (0.0, 0.0, math.pi / 2)
    # And back: the yaw is the turn, not also part of the offset.
    assert v1_from_transform(transform) == (90.0, [100.0, 0.0, 0.0, 0.0, 0.0])


def test_the_spec_gives_the_same_xacro_origin_as_the_app(parts_catalog):
    spec_, found = validate(REQUEST, parts_catalog)
    assert found == [] and spec_ is not None
    parts, turns, offsets, found = manifest_v1.catalog_chain(spec_, parts_catalog)
    assert found == []
    assert [p.id for p in parts] == ["pedestal_large", "ur10e", "robotiq_2f85"]
    assert turns == {"ur10e": 90.0} and offsets == {"ur10e": (100.0, 0.0, 0.0, 0.0, 0.0)}
    xacro = Assembly.of(*parts, turns=turns, offsets=offsets).xacro()
    # One joint carries both, in metres and radians; nothing is turned twice.
    assert '<origin xyz="0.1 0 0" rpy="0 0 1.5708"/>' in xacro
    assert xacro.count('rpy="0 0 1.5708"') == 1


@pytest.mark.parametrize("turn, offset", MAPPINGS)
def test_round_trips_keep_the_transform(turn, offset):
    transform = transform_from_v1(turn, offset)
    back_turn, back_offset = v1_from_transform(transform)
    assert math.isclose(back_turn, (turn + 180) % 360 - 180, abs_tol=1e-9)
    for got, want in zip(back_offset[:3], offset[:3], strict=True):
        assert math.isclose(got, want, abs_tol=1e-9)
    again = transform_from_v1(back_turn, back_offset)
    # The same pose: translation and rotation within the declared tolerances.
    for a, b in zip(again.translation_m, transform.translation_m, strict=True):
        assert abs(a - b) <= spec.TRANSLATION_TOLERANCE_M
    angle = spec.rotation_angle(spec.quaternion(again.rpy()), spec.quaternion(transform.rpy()))
    assert angle <= 1e-7  # acos near 1 costs digits: 1e-14 in the dot is 1.4e-7 rad


def test_a_quaternion_is_the_same_rotation_as_its_rpy():
    rpy = (0.3, -1.1, 2.5)
    q = spec.quaternion(rpy)
    assert all(math.isclose(a, b, abs_tol=1e-12) for a, b in zip(spec.rpy(q), rpy, strict=True))
    both = Transform(translation_m=(0, 0, 0), rpy_rad=rpy, quaternion_xyzw=tuple(-v for v in q))
    assert both.rpy() == rpy  # -q is the same rotation, so they agree
    only_q = Transform(translation_m=(0, 0, 0), quaternion_xyzw=q)
    assert spec.rotation_angle(spec.quaternion(only_q.rpy()), q) < 1e-7
    with pytest.raises(ValueError, match="length"):
        Transform(translation_m=(0, 0, 0), quaternion_xyzw=(0, 0, 0, 2))


# Validation --------------------------------------------------------------------------------


@pytest.mark.parametrize("name", INVALID)
def test_invalid_specs_are_refused_with_a_field_path(name, parts_catalog):
    data, expected = INVALID[name]
    result, found = validate(data, parts_catalog)
    assert result is None
    assert codes(found) == expected
    assert all(d.next_action for d in found)


@pytest.mark.parametrize("name", ["transform left out", "no rotation"])
def test_a_missing_placement_or_rotation_shows_the_shape_of_a_transform(name):
    """#497: an agent got "Field required" and "Correct the value." and needed four calls."""
    found = validate(INVALID[name][0])[1]
    assert found[0].expected == spec.TRANSFORM_SHAPE
    assert "rpy_rad" in found[0].next_action and "even when it is zero" in found[0].next_action


def test_resolve_assembly_shows_the_whole_spec_in_its_input_schema():
    """#497: the input said only "schemas/assembly-spec-1.schema.json", a file an agent cannot
    open; one searched the whole disk for it for two minutes."""
    from rdsa.service.resolved import ResolveInput

    text = json.dumps(ResolveInput.model_json_schema())
    assert "$ref" not in text and "$defs" not in text
    instance = ResolveInput.model_json_schema()["properties"]["spec"]["properties"]["instances"]
    assert "transform" in instance["items"]["required"]
    assert "rpy_rad" in instance["items"]["properties"]["transform"]["properties"]


def test_non_finite_numbers_are_refused():
    result, found = validate(NOT_FINITE)
    assert result is None
    assert codes(found) == [["SPEC_NOT_FINITE", "instances[1].transform.translation_m[0]"]]


def test_unknown_parts_and_frames_need_the_catalog(parts_catalog):
    data = with_instances((2, {"source": {"kind": "catalog", "part": "robotiq_9f"}}))
    assert validate(data)[1] == []  # without a catalog the structure is fine
    assert codes(validate(data, parts_catalog)[1]) == [["PART_NOT_FOUND",
                                                  "instances[2].source.part"]]
    # The 2F-85 has a tool point but no flange.
    data = {**REQUEST, "instances": [*REQUEST["instances"], {
        "id": "camera", "source": {"kind": "catalog", "part": "robotiq_2f140"},
        "parent": {"instance": "gripper", "frame": "flange"}, "transform": ident()}]}
    result, found = validate(data, parts_catalog)
    assert codes(found) == [["SPEC_MISSING_FRAME", "instances[3].parent.frame"]]
    assert found[0].expected == ["mount", "tcp"]
    # A declared frame can be used.
    data["instances"][2] = {**data["instances"][2], "frames": {"flange": {"transform": ident()}}}
    assert validate(data, parts_catalog)[1] == []


def test_the_catalog_rules_still_hold(parts_catalog):
    spec_, _ = validate(with_instances((2, {"parent": {"instance": "pedestal",
                                                       "frame": "flange"}})), parts_catalog)
    assert spec_ is not None
    _, found = manifest_parts_v1(spec_, parts_catalog)
    assert [d.code for d in found] == ["SPEC_UNSUPPORTED_COMBINATION"]
    spec_, _ = validate(with_instances((1, {"transform": ident(x=10.5)})), parts_catalog)
    assert spec_ is not None
    assert [d.code for d in manifest_parts_v1(spec_, parts_catalog)[1]] == ["SPEC_OUT_OF_RANGE"]
    spec_, _ = validate(with_instances((2, {"parent": {"instance": "arm", "frame": "mount"}})),
                        parts_catalog)
    assert spec_ is not None
    assert [d.code for d in manifest_parts_v1(spec_, parts_catalog)[1]] == [
        "SPEC_UNSUPPORTED_COMBINATION"]


# Manifests of v1 ---------------------------------------------------------------------------


def test_a_catalog_manifest_round_trips(parts_catalog):
    result = import_manifest_v1(MANIFESTS["catalog"])
    assert result.status == "complete" and result.missing == ()
    assert result.model_revision == "06935595781fa444"
    spec_ = AssemblySpec.model_validate(result.spec)
    assert spec_.instances[1].source.revision == "a" * 40  # the pinned commit
    assert spec_.instances[0].source.revision is None  # rdsa_parts: source not known
    assert codes(result.notes) == [["SOURCE_UNPINNED", "parts[0]"]]
    parts, found = manifest_parts_v1(spec_, parts_catalog)
    assert found == []
    keys = ("type", "id", "name", "custom", "turn_degrees", "offset")
    assert parts == [{k: p[k] for k in keys} for p in MANIFESTS["catalog"]["parts"]]
    assert result.source_record == MANIFESTS["catalog"]  # kept apart, as it was


def test_a_turned_manifest_keeps_its_null_revision(parts_catalog):
    result = import_manifest_v1(MANIFESTS["turned"])
    assert result.status == "complete" and result.model_revision is None
    spec_ = AssemblySpec.model_validate(result.spec)
    arm = spec_.instances[1].transform
    assert arm.translation_m == (0.1, 0.0, 0.0) and arm.rpy_rad == (0.0, 0.0, math.pi / 2)
    parts, _ = manifest_parts_v1(spec_, parts_catalog)
    assert [(p["turn_degrees"], p["offset"]) for p in parts] == [
        (0, [0, 0, 0, 0, 0]), (90.0, [100.0, 0.0, 0.0, 0.0, 0.0]),
        (-45.0, [0.0, 0.0, 5.0, -180.0, -30.0])]  # 180 is -180, as the page shows it


def test_custom_parts_ask_for_their_files():
    for name in ("mixed", "custom only"):
        result = import_manifest_v1(MANIFESTS[name])
        assert result.status == "partial"
        custom = [p for p in MANIFESTS[name]["parts"] if p["custom"]][0]
        assert [d.code for d in result.missing] == ["MANIFEST_MISSING_CUSTOM_ASSET"]
        assert result.missing[0].entity == custom["id"]
        assert "#249" in (result.missing[0].next_action or "")
        # Never an invented handle, pin or frame: the draft says null.
        draft = {i["id"]: i for i in result.spec["instances"]}
        assert draft[custom["id"]]["source"] == {"kind": "local", "handle": None}
        assert set(draft[custom["id"]]) == {"id", "source", "transform", *(
            ["parent"] if "parent" in draft[custom["id"]] else [])}
    mixed = import_manifest_v1(MANIFESTS["mixed"])
    # The browser names no package for its catalog parts: unpinned, said so.
    assert codes(mixed.notes) == [["SOURCE_UNPINNED", "parts[0]"]]
    assert mixed.spec["instances"][1]["transform"] == {
        "translation_m": [0.0, 0.0, 0.01], "rpy_rad": [0.0, 0.0, math.radians(30)]}


def test_a_left_out_placement_is_not_zero():
    result = import_manifest_v1(MANIFESTS["placement left out"])
    assert result.status == "partial"
    assert codes(result.missing) == [["MANIFEST_MISSING_TRANSFORM", "parts[0]"]]
    assert result.spec["instances"][0]["transform"] is None


def test_manifests_that_are_not_v1_are_refused():
    assert codes(import_manifest_v1(MANIFESTS["version 2"]).missing) == [
        ["MANIFEST_UNSUPPORTED_VERSION", "version"]]
    assert import_manifest_v1(MANIFESTS["upside down"]).status == "rejected"


# The published schema and the shared cases -------------------------------------------------


def schema() -> dict:
    document = AssemblySpec.model_json_schema(by_alias=True)
    document["$id"] = "https://github.com/sshaizkhan/robot-description-setup-assistant/" \
        "schemas/assembly-spec-1.schema.json"
    document["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    return document


def cases() -> dict:
    return {
        "request": REQUEST,
        "request_v1_parts": [
            {"type": "base", "id": "pedestal_large", "name": "Pedestal (Large)",
             "custom": False, "turn_degrees": 0, "offset": [0, 0, 0, 0, 0]},
            {"type": "arm", "id": "ur10e", "name": "UR10e", "custom": False,
             "turn_degrees": 90.0, "offset": [100.0, 0.0, 0.0, 0.0, 0.0]},
            {"type": "end_effector", "id": "robotiq_2f85", "name": "Robotiq 2F-85",
             "custom": False, "turn_degrees": 0, "offset": [0, 0, 0, 0, 0]}],
        "invalid": [{"name": name, "spec": data, "codes": expected}
                    for name, (data, expected) in INVALID.items()],
        "manifests": [{"name": name, "manifest": manifest, **_imported(manifest)}
                      for name, manifest in MANIFESTS.items()],
        "mappings": [{"turn_degrees": turn, "offset": offset,
                      **transform_from_v1(turn, offset).model_dump(mode="json",
                                                                   exclude_none=True),
                      "back": list(v1_from_transform(transform_from_v1(turn, offset)))}
                     for turn, offset in MAPPINGS],
    }


def _imported(manifest: dict) -> dict:
    result = import_manifest_v1(manifest)
    return {"status": result.status, "spec": result.spec,
            "model_revision": result.model_revision,
            "missing": codes(result.missing), "notes": codes(result.notes)}


def test_the_request_gives_the_v1_parts(parts_catalog):
    spec_, _ = validate(REQUEST, parts_catalog)
    assert spec_ is not None
    assert manifest_parts_v1(spec_, parts_catalog) == (cases()["request_v1_parts"], [])


@pytest.mark.parametrize("path, make", [(CASES, cases), (SCHEMA_FILE, schema)])
def test_the_shared_files_are_current(path, make):
    text = json.dumps(make(), indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text, \
        f"run RDSA_WRITE_CASES=1 pytest {Path(__file__).name} to write {path.name}"


@pytest.mark.parametrize("pitch", [math.pi / 2, -math.pi / 2])
@pytest.mark.parametrize("roll, yaw", [(0.0, 0.0), (math.pi / 2, 0.0), (0.4, -1.1),
                                       (-2.0, 2.5)])
def test_a_pitch_of_a_quarter_turn_keeps_its_roll_and_yaw(roll, pitch, yaw):
    """At pitch +-pi/2, roll and yaw turn about one axis: the rotation must survive rpy()."""
    q = spec.quaternion((roll, pitch, yaw))
    back = spec.rpy(q)
    assert back[1] == pytest.approx(pitch)
    assert spec.rotation_angle(spec.quaternion(back), q) < 1e-9
