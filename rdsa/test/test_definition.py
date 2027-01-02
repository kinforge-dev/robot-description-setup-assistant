"""RobotDefinition v1 (#292). Needs no ROS.

The cases are also written to frontend/src/__tests__/definitionCases.json (RDSA_WRITE_CASES=1),
which frontend/src/__tests__/robotDefinition.test.ts reads, so the browser checks drafts the
same way. RDSA_WRITE_CASES=1 also writes the expected normalized example and the schema.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from pathlib import Path

import pytest
from rdsa.contracts import definition as D
from rdsa.contracts.definition import RobotDefinition, approve, identity, readiness, validate
from rdsa.contracts.diagnostics import DiagnosticError

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "schemas" / "examples" / "robot-definition"
ARM = EXAMPLES / "two_link_arm.yaml"
NORMALIZED = EXAMPLES / "two_link_arm.normalized.json"
INVALID = EXAMPLES / "two_link_arm.invalid.yaml"
CASES = ROOT / "frontend" / "src" / "__tests__" / "definitionCases.json"
SCHEMA_FILE = ROOT / "schemas" / "robot-definition-1.schema.json"


def codes(found) -> list[list[str | None]]:
    return [[d.code, d.path] for d in found]


def arm() -> RobotDefinition:
    definition, found = D.load_file(ARM)
    assert definition is not None, codes(found)
    assert found == []
    return definition


def data() -> dict:
    return arm().dump()


def changed(change) -> dict:
    document = copy.deepcopy(data())
    change(document)
    return document


# Round trips -------------------------------------------------------------------------------


def test_the_example_reads_into_si_and_records_each_conversion():
    definition = arm()
    j1 = definition.joint("j1")
    assert j1 is not None and j1.origin is not None and j1.limit is not None
    assert j1.origin.translation_m == (0.0, 0.0, 0.1)  # 100 mm, exactly 0.1
    assert j1.limit.lower == 0.0  # a zero limit is a value, not a gap
    assert j1.limit.upper == math.pi
    assert definition.provenance["joints.j1.origin.translation_m"].formula == \
        "[0, 0, 100] mm as m"
    upper = definition.provenance["joints.j1.limit.upper"]
    assert (upper.provenance, upper.source, upper.formula) == \
        ("user", "source:joint_table", "180 deg as rad")


def test_the_normalized_example_is_current():
    text = D.to_json(arm())
    if os.environ.get("RDSA_WRITE_CASES"):
        NORMALIZED.write_text(text, encoding="utf-8")
    assert NORMALIZED.read_text(encoding="utf-8") == text, \
        f"run RDSA_WRITE_CASES=1 pytest {Path(__file__).name} to write {NORMALIZED.name}"


def test_json_and_yaml_round_trips_keep_the_identity(tmp_path):
    definition = arm()
    for name, text in (("a.json", D.to_json(definition)), ("a.yaml", D.to_yaml(definition))):
        (tmp_path / name).write_text(text, encoding="utf-8")
        again, found = D.load_file(tmp_path / name)
        assert found == [] and again == definition
        assert identity(again) == identity(definition)
    shuffled = json.loads(D.to_json(definition), object_pairs_hook=lambda p: dict(reversed(p)))
    assert identity(validate(shuffled)[0]) == identity(definition)  # key order says nothing
    assert identity(definition).startswith("sha256:")


def test_unknown_and_null_are_the_same_and_zero_is_not():
    left_out = changed(lambda d: d["links"][0]["inertial"].pop("mass_kg"))
    as_null = changed(lambda d: d["links"][0]["inertial"].update(mass_kg=None))
    as_zero = changed(lambda d: d["links"][0]["inertial"].update(mass_kg=0))
    a, b, c = (validate(x)[0] for x in (left_out, as_null, as_zero))
    assert a is not None and b is not None and c is not None
    assert identity(a) == identity(b) != identity(c)


# Drafts and readiness ----------------------------------------------------------------------


def test_an_omitted_axis_is_one_question_and_no_handle_but_the_draft_saves(tmp_path):
    document = changed(lambda d: d["joints"][0].pop("axis"))
    draft, found = validate(document)
    assert draft is not None and found == []  # saveable
    (tmp_path / "draft.json").write_text(D.to_json(draft), encoding="utf-8")
    assert D.load_file(tmp_path / "draft.json")[0] == draft
    ready = readiness(draft, "kinematic")
    assert ready.status == "needs_input"
    assert codes(ready.questions) == [["DEFINITION_MISSING_AXIS", "joints[0].axis"]]
    assert ready.questions[0].category == "input" and ready.questions[0].entity == "j1"
    with pytest.raises(DiagnosticError) as raised:
        approve(draft, "kinematic")
    assert codes(raised.value.diagnostics) == codes(ready.questions)


def test_readiness_separates_kinematic_geometry_and_dynamic_facts():
    definition = arm()
    assert readiness(definition, "kinematic").status == "ready"
    assert codes(readiness(definition, "ros2_description").questions) == [
        ["DEFINITION_MISSING_UNIT", "links[1].geometry[0].mesh.unit"]]
    assert readiness(definition, "ros2_description").profile == "urdf"
    assert codes(readiness(definition, "mjcf").questions) == [
        ["DEFINITION_MISSING_UNIT", "links[1].geometry[0].mesh.unit"],
        ["DEFINITION_MISSING_MASS", "links[1].inertial.mass_kg"],
        ["DEFINITION_MISSING_CENTER_OF_MASS", "links[1].inertial.center_of_mass"],
        ["DEFINITION_MISSING_INERTIA", "links[1].inertial.inertia"]]
    component = approve(definition, "kinematic")
    assert component.identity == identity(definition) and component.profile == "kinematic"
    answered = validate(changed(lambda d: d["links"][1]["geometry"][0]["mesh"]
                                .update(unit="mm")))[0]
    assert answered is not None and approve(answered, "urdf").profile == "urdf"
    with pytest.raises(DiagnosticError) as raised:
        readiness(definition, "warp_drive")
    assert raised.value.diagnostics[0].code == "DEFINITION_UNKNOWN_PROFILE"


def test_a_label_can_change_without_breaking_a_reference():
    renamed = changed(lambda d: (d["links"][1].update(name="Forearm"),
                                 d["frames"][2].update(name="Gripper point")))
    definition, found = validate(renamed)
    assert definition is not None and found == []
    assert definition.frames[2].link == "link1"
    assert definition.joint("j1").child == "link1"  # type: ignore[union-attr]
    assert codes(readiness(definition, "urdf").questions) == \
        codes(readiness(arm(), "urdf").questions)


# What cannot be saved ----------------------------------------------------------------------


def test_the_invalid_sibling_points_to_its_fields():
    definition, found = D.load_file(INVALID)
    assert definition is None
    assert codes(found) == [["DEFINITION_DUPLICATE_ID", "links[2].id"],
                            ["DEFINITION_CYCLE", "joints[0].parent"]]
    assert found[1].observed == ["link1", "link2", "link1"]


def broken() -> dict[str, tuple[dict, list[list[str]]]]:
    """Drafts that cannot be saved, with what each must report. Shared with the browser."""
    def joint(**change):
        return changed(lambda d: d["joints"][0].update(change))
    return {
        "unknown child": (joint(child="link9"),
                          [["DEFINITION_UNKNOWN_LINK", "joints[0].child"]]),
        "self joint": (joint(child="base_link"),
                       [["DEFINITION_CYCLE", "joints[0].child"],
                        ["DEFINITION_ROOT_HAS_PARENT", "joints[0].child"]]),
        "unknown root": (changed(lambda d: d.update(root="link9")),
                         [["DEFINITION_UNKNOWN_LINK", "root"]]),
        "frame on unknown link": (changed(lambda d: d["frames"][1].update(link="link9")),
                                  [["DEFINITION_UNKNOWN_LINK", "frames[1].link"]]),
        "frame id of a link": (changed(lambda d: d["frames"][0].update(id="link1")),
                               [["DEFINITION_DUPLICATE_ID", "frames[0].id"]]),
        "second parent": (changed(lambda d: d["joints"].append(
            {**d["joints"][0], "id": "j2"})),
            [["DEFINITION_MULTIPLE_PARENTS", "joints[1].child"]]),
        "axis not unit": (joint(axis=[0, 0, 2]), [["DEFINITION_AXIS_NOT_UNIT", "joints[0].axis"]]),
        "limits swapped": (joint(limit={"lower": 1, "upper": -1}),
                           [["DEFINITION_LIMIT_ORDER", "joints[0].limit.lower"]]),
        "coupled to nothing": (joint(coupling={"joint": "j9", "multiplier": 1}),
                               [["DEFINITION_UNKNOWN_JOINT", "joints[0].coupling.joint"]]),
        "coupled to itself": (joint(coupling={"joint": "j1", "multiplier": 1}),
                              [["DEFINITION_COUPLING_CYCLE", "joints[0].coupling.joint"]]),
        "unknown mesh unit": (changed(lambda d: d["links"][0]["geometry"][0]["mesh"]
                                      .update(unit="furlong")),
                              [["DEFINITION_UNKNOWN_UNIT", "links[0].geometry[0].mesh.unit"]]),
        "box with a mesh": (changed(lambda d: d["links"][0]["geometry"][0].update(shape="box")),
                            [["DEFINITION_GEOMETRY_SHAPE", "links[0].geometry[0].mesh"]]),
        "provenance of nothing": (changed(lambda d: d["provenance"].update(
            {"joints.j9.axis": {"provenance": "user"}})),
            [["DEFINITION_UNKNOWN_PROVENANCE_PATH", "provenance.joints.j9.axis"]]),
    }


@pytest.mark.parametrize("name", list(broken()))
def test_a_corrupt_draft_names_the_field(name):
    document, expected = broken()[name]
    definition, found = validate(document)
    assert definition is None
    assert codes(found) == expected


@pytest.mark.parametrize("text, fmt, code", [
    ('{"id": "a", "id": "b"}', "json", "DEFINITION_PARSE_ERROR"),
    ('{"mass_kg": NaN}', "json", "DEFINITION_PARSE_ERROR"),
    ("id: a\nid: b\n", "yaml", "DEFINITION_PARSE_ERROR"),
    ("!!python/object/apply:os.system ['true']\n", "yaml", "DEFINITION_PARSE_ERROR"),
])
def test_text_is_parsed_safely(text, fmt, code):
    assert D.parse(text, fmt)[1][0].code == code


@pytest.mark.parametrize("change, expected", [
    (lambda d: d["links"][0]["inertial"].update(mass_kg=float("nan")),
     [["DEFINITION_NOT_FINITE", "links[0].inertial.mass_kg"]]),
    (lambda d: d["joints"][0].update(origin={"translation_m": [0, 0, 0.1]}),
     [["DEFINITION_INVALID_FIELD", "joints[0].origin"]]),
    (lambda d: d["joints"][0]["limit"].update(upper={"value": 90, "unit": "mm"}),
     [["DEFINITION_UNIT_MISMATCH", "joints[0].limit.upper"]]),
    (lambda d: d["joints"][0].update(type="sliding", limit={"upper": {"value": 1, "unit": "m"}}),
     [["DEFINITION_UNIT_NOT_ALLOWED", "joints[0].limit.upper"]]),
    (lambda d: d["joints"][0]["limit"].update(effort={"value": 3, "unit": "ft lb"}),
     [["DEFINITION_UNKNOWN_UNIT", "joints[0].limit.effort"]]),
    (lambda d: d["links"][0].update(colour="red"),
     [["DEFINITION_UNKNOWN_FIELD", "links[0].colour"]]),
])
def test_numbers_and_units_are_checked_at_the_boundary(change, expected):
    definition, found = validate(changed(change))
    assert definition is None and codes(found) == expected


def test_quantities_convert_by_joint_type_and_unit():
    prismatic = changed(lambda d: d["joints"][0].update(
        type="prismatic", limit={"lower": {"value": -50, "unit": "mm"},
                                 "upper": {"value": 2, "unit": "in"},
                                 "effort": {"value": 40, "unit": "N"},
                                 "velocity": {"value": 250, "unit": "mm/s"}}))
    limit = validate(prismatic)[0].joint("j1").limit  # type: ignore[union-attr]
    assert (limit.lower, limit.upper, limit.effort, limit.velocity) == \
        (-0.05, 2 * 0.0254, 40.0, 0.25)
    heavy = changed(lambda d: d["links"][0]["inertial"].update(mass_kg={"value": 500,
                                                                        "unit": "g"}))
    assert validate(heavy)[0].links[0].inertial.mass_kg == 0.5  # type: ignore[union-attr]


def test_a_coupled_finger_and_warnings_that_still_save():
    document = changed(lambda d: (
        d["links"].append({"id": "finger"}),
        d["joints"].append({"id": "j2", "type": "revolute", "parent": "link1",
                            "child": "finger", "coupling": {"joint": "j1", "multiplier": -1,
                                                            "offset": {"value": 10,
                                                                       "unit": "deg"}}}),
        d["joints"].append({"id": "j3", "type": "fixed", "parent": "link1",
                            "child": "tip", "axis": [0, 0, 1]}),
        d["links"].append({"id": "tip"})))
    definition, found = validate(document)
    assert definition is not None
    assert codes(found) == [["DEFINITION_AXIS_ON_FIXED", "joints[2].axis"]]
    assert found[0].severity == "warning"
    assert definition.joint("j2").coupling.offset == math.radians(10)  # type: ignore[union-attr]


def test_inertia_has_to_be_physical_for_the_dynamic_profile():
    bad = changed(lambda d: d["links"][0]["inertial"]["inertia"].update(izz=0.05))
    definition = validate(bad)[0]
    assert definition is not None
    # The root's mass is the mounting's: it is never asked for, but a wrong one is reported.
    assert ["DEFINITION_INERTIA_INVALID", "links[0].inertial.inertia"] not in \
        codes(readiness(definition, "dynamic").questions)
    moved = changed(lambda d: d["links"][1].update(inertial=d["links"][0]["inertial"]
                                                   | {"inertia": {**d["links"][0]["inertial"][
                                                       "inertia"], "izz": 0.05}}))
    assert ["DEFINITION_INERTIA_INVALID", "links[1].inertial.inertia"] in \
        codes(readiness(validate(moved)[0], "dynamic").questions)
    turned = D.Inertia(ixx=2, ixy=1, ixz=0, iyy=2, iyz=0, izz=1)  # principal 1, 1, 3
    assert D.principal_moments(turned) == pytest.approx((1, 1, 3))
    assert not D._physical(turned)  # 3 > 1 + 1


def test_frames_and_links_each_kind_needs():
    tool = changed(lambda d: (d.update(kind="end_effector"),
                              d.update(frames=[f for f in d["frames"] if f["role"] != "tcp"])))
    assert ["DEFINITION_MISSING_FRAME", "frames"] in \
        codes(readiness(validate(tool)[0], "kinematic").questions)
    lonely = changed(lambda d: d["links"].append({"id": "spare"}))
    assert codes(readiness(validate(lonely)[0], "kinematic").questions) == [
        ["DEFINITION_DISCONNECTED", "links[2]"]]
    rootless = changed(lambda d: d.pop("root"))
    question = readiness(validate(rootless)[0], "kinematic").questions[0]
    assert (question.code, question.expected) == ("DEFINITION_MISSING_ROOT", ["base_link"])
    bare = changed(lambda d: d["links"][1].update(geometry=[]))
    assert codes(readiness(validate(bare)[0], "planning").questions)[-1] == \
        ["DEFINITION_MISSING_COLLISION", "links[1].geometry"]


# Versions ----------------------------------------------------------------------------------


def test_a_future_major_version_fails_and_leaves_the_file(tmp_path):
    path = tmp_path / "future.yaml"
    path.write_text(ARM.read_text(encoding="utf-8").replace('version: "1.0"', 'version: "2.0"'),
                    encoding="utf-8")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    definition, found = D.load_file(path)
    assert definition is None
    assert codes(found) == [["DEFINITION_UNSUPPORTED_VERSION", "version"]]
    assert D.migrate_file(path, tmp_path / "out.yaml")[0] is None
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert not (tmp_path / "out.yaml").exists()


def test_a_later_minor_version_reads_and_migration_writes_a_copy(tmp_path):
    source = tmp_path / "arm.yaml"
    source.write_text(ARM.read_text(encoding="utf-8").replace('version: "1.0"',
                                                              'version: "1.3"'),
                      encoding="utf-8")
    before = source.read_bytes()
    assert D.migrate_file(source, source)[1][0].code == "DEFINITION_DESTINATION_EXISTS"
    migrated, found = D.migrate_file(source, tmp_path / "arm.json")
    assert migrated is not None and found == []
    assert source.read_bytes() == before
    assert D.load_file(tmp_path / "arm.json")[0] == migrated
    assert migrated.version == D.VERSION


# The published schema and the shared cases -------------------------------------------------


def schema() -> dict:
    document = RobotDefinition.model_json_schema(by_alias=True)
    document["$id"] = "https://github.com/sshaizkhan/robot-description-setup-assistant/" \
        "schemas/robot-definition-1.schema.json"
    document["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    return document


def cases() -> dict:
    definition = arm()
    no_axis = changed(lambda d: d["joints"][0].pop("axis"))
    drafts = {"example": definition.dump(), "no axis": no_axis,
              "no root": changed(lambda d: d.pop("root")),
              "spare link": changed(lambda d: d["links"].append({"id": "spare"})),
              "closed chain kept": changed(lambda d: d["extensions"].update(
                  {"rdsa.closed_chain": [{"id": "j9", "type": "revolute", "parent": "base_link",
                                          "child": "link1"}]})),
              "no tcp": changed(lambda d: (d.update(kind="end_effector"), d.update(
                  frames=[f for f in d["frames"] if f["role"] != "tcp"])))}
    return {
        "profiles": {name: list(facets) for name, facets in D.PROFILES.items()},
        "target_profiles": D.TARGET_PROFILES,
        "drafts": [{"name": name, "definition": document, "readiness": {
            profile: codes(readiness(validate(document)[0], profile).questions)  # type: ignore
            for profile in D.PROFILES}} for name, document in drafts.items()],
        "invalid": [{"name": name, "definition": document, "codes": expected}
                    for name, (document, expected) in broken().items()],
        "unsupported": {**definition.dump(), "version": "2.0"},
    }


def test_python_schema_accepts_the_example():
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(json.loads(NORMALIZED.read_text(encoding="utf-8")), schema())


@pytest.mark.parametrize("path, make", [(CASES, cases), (SCHEMA_FILE, schema)])
def test_the_shared_files_are_current(path, make):
    text = json.dumps(make(), indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text, \
        f"run RDSA_WRITE_CASES=1 pytest {Path(__file__).name} to write {path.name}"


def test_every_registered_target_has_a_readiness_profile():
    """#495: readiness for webots_proto failed with DEFINITION_UNKNOWN_PROFILE. Every target
    of the registry now names one, and a simulator's needs a moving link's mass."""
    from rdsa.targets.builtin import default_registry

    ids = {found["id"] for found in default_registry().capabilities()} - {"registered"}
    assert ids <= set(D.TARGET_PROFILES), ids - set(D.TARGET_PROFILES)
    definition = arm()  # link 1 moves and has no inertial
    for target in ("webots_proto", "isaac_lab_cfg"):
        ready = readiness(definition, target)
        assert ready.profile == "dynamic"
        assert ["DEFINITION_MISSING_MASS", "links[1].inertial.mass_kg"] in codes(ready.questions)
    assert readiness(definition, "ros2_control_mock").profile == "urdf"
    scene = readiness(definition, "gltf_scene")
    assert scene.profile == "geometry"
    assert not [c for c in codes(scene.questions) if "INERTIA" in c[0] or "MASS" in c[0]]
