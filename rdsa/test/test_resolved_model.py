"""ResolvedModel 1.1: legacy documents, unknowns, declared defaults and loop closures (#471).

Needs no ROS. The legacy document was written by ResolvedModel 1.0 (master 97b1daf) and is
committed as it came out, so a later change of the reader cannot rewrite it to agree.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.contracts.model import VERSION, ResolvedModel, Trace, read_model
from rdsa.export.simtree import tree
from rdsa.resolve import _pose, _times, place_frames, read_urdf
from rdsa.targets.builtin import default_registry
from test_resolve import LOOP

LEGACY = Path(__file__).parent / "fixtures" / "resolved-model" / "legacy-1.0.json"


def dump(model: ResolvedModel) -> dict:
    return model.model_dump(mode="json", by_alias=True)


def test_the_version_is_1_1_and_only_adds_keys():
    assert VERSION == "1.1"
    legacy = json.loads(LEGACY.read_text(encoding="utf-8"))
    current = dump(read_model(legacy))
    # Every key of 1.0 is there with the same value; 1.1 only adds keys with empty defaults.
    added: list[tuple[str, object]] = []

    def strip(value, path=""):
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                if key in ("relations", "defaults", "unknown", "dynamics"):
                    added.append((key, item))
                else:
                    out[key] = strip(item, f"{path}.{key}")
            return out
        if isinstance(value, list):
            return [strip(item, path) for item in value]
        return value

    assert strip(current) == legacy
    assert {key for key, _ in added} == {"relations", "defaults", "unknown", "dynamics"}
    assert all(item in ([], None) for _, item in added)


def test_a_legacy_document_keeps_units_frames_and_source_facts():
    model = read_model(json.loads(LEGACY.read_text(encoding="utf-8")))
    assert model.version == "1.0"  # read as written, not relabelled
    body = model.link("body")
    assert body.inertial.mass_kg == 0.735 and body.inertial.unknown == ()
    assert body.inertial.inertia == (0.00031, 0.0000012, 0.0, 0.00029, 0.0, 0.00012)
    assert body.inertial.origin.rpy == (0.0, 0.0, 0.25)
    mesh = next(g for g in body.geometry if g.shape == "mesh")
    assert mesh.scale == (0.001, 0.001, 0.001)  # millimetres to metres, kept as written
    assert mesh.asset_sha256 == "ab" * 32
    assert model.joint("mount").origin.rpy[2] == 1.5707963267948966  # full precision
    slide = model.joint("slide")
    assert (slide.limit.lower, slide.limit.upper, slide.limit.effort) == (0.0, 0.025, 40.0)
    assert slide.defaults == ()
    tcp = model.frame("tool.tcp")
    assert tcp.trace.confidence == "datasheet" and tcp.trace.source == "tool datasheet rev B"
    assert model.identity.urdf_sha256 and model.identity.assets_sha256
    assert [e.tag for e in model.extensions] == ["transmission"]


def test_another_major_version_or_a_broken_document_is_refused():
    legacy = json.loads(LEGACY.read_text(encoding="utf-8"))
    with pytest.raises(DiagnosticError) as error:
        read_model({**legacy, "version": "2.0"})
    assert [(d.code, d.path) for d in error.value.diagnostics] == [
        ("MODEL_UNSUPPORTED_VERSION", "version")]
    with pytest.raises(DiagnosticError) as error:
        read_model({**legacy, "links": [{"name": "a", "inertial": {"mass_kg": "heavy"}}]})
    assert {d.code for d in error.value.diagnostics} == {"MODEL_MALFORMED"}
    assert any(d.path.startswith("links.0.inertial") for d in error.value.diagnostics)


ASYMMETRIC_TCP = ((0.021, -0.014, 0.131), (0.1, -0.2, 0.3))
UNKNOWNS = f"""<robot name="tool">
  <link name="flange"/>
  <link name="body"><inertial><inertia ixx="0.001" iyy="0.001" izz="0.001"/></inertial>
    <visual><geometry><box size="0.05 0.05 0.1"/></geometry></visual></link>
  <link name="finger_a"/><link name="finger_b"/><link name="tcp"/>
  <joint name="mount" type="fixed"><parent link="flange"/><child link="body"/></joint>
  <joint name="finger_a" type="prismatic"><parent link="body"/><child link="finger_a"/>
    <origin xyz="0 0.01 0.09"/><limit lower="0" upper="0.04"/></joint>
  <joint name="finger_b" type="prismatic"><parent link="body"/><child link="finger_b"/>
    <origin xyz="0 -0.01 0.09"/><axis xyz="0 -1 0"/><limit lower="0" upper="0.04"/>
    <mimic joint="finger_a" multiplier="0.5"/></joint>
  <joint name="tool_point" type="fixed"><parent link="body"/><child link="tcp"/>
    <origin xyz="{' '.join(map(str, ASYMMETRIC_TCP[0]))}"
            rpy="{' '.join(map(str, ASYMMETRIC_TCP[1]))}"/></joint>
</robot>"""


def test_a_missing_mass_or_limit_stays_unknown_never_a_measured_zero():
    model = read_urdf(UNKNOWNS)
    body = model.link("body").inertial
    assert body.unknown == ("mass_kg", "inertia.ixy", "inertia.ixz", "inertia.iyz")
    assert body.trace.confidence != "measured"
    found = {d.code: d for d in model.unknowns}
    assert found["INERTIAL_INCOMPLETE"].entity == "body"
    assert found["INERTIAL_INCOMPLETE"].path == "links.body.inertial"
    assert found["INERTIAL_INCOMPLETE"].observed == list(body.unknown)
    limit = model.joint("finger_a").limit
    assert (limit.effort, limit.velocity) == (None, None)  # not given: None, not 0
    # and the unknowns survive a round trip through the wire contract
    again = read_model(json.loads(json.dumps(dump(model))))
    assert again == model


def test_joint_damping_and_friction_are_kept_and_a_missing_one_stays_unknown():
    model = read_urdf(UNKNOWNS.replace('<limit lower="0" upper="0.04"/></joint>',
                                       '<limit lower="0" upper="0.04"/>'
                                       '<dynamics damping="0.7"/></joint>', 1))
    assert model.joint("finger_a").dynamics.model_dump() == {"damping": 0.7, "friction": None}
    assert model.joint("finger_b").dynamics is None
    assert read_model(json.loads(json.dumps(dump(model)))) == model


def test_declared_defaults_are_named():
    model = read_urdf(UNKNOWNS)
    assert model.joint("finger_a").defaults == ("axis",)
    assert model.joint("finger_a").axis == (1.0, 0.0, 0.0)  # URDF's own default
    assert model.joint("finger_b").defaults == ("mimic.offset",)
    assert model.joint("mount").defaults == ()


def test_an_asymmetric_tool_point_keeps_its_full_pose():
    model = read_urdf(UNKNOWNS)
    (frame,) = place_frames(model, [("tool.tcp", "tool", "tcp",
                                     Trace(provenance="sourced", confidence="datasheet"))])
    from rdsa.contracts.model import Origin
    expected = _times(_pose(Origin()), _pose(Origin(xyz=ASYMMETRIC_TCP[0],
                                                    rpy=ASYMMETRIC_TCP[1])))
    flat = tuple(expected[i][3] for i in range(3)) + tuple(
        expected[i][j] for i in range(3) for j in range(3))
    assert frame.pose_at_zero == flat
    # Off every axis: no swap of x and y, no lost sign, no rounding.
    assert frame.pose_at_zero[:3] == ASYMMETRIC_TCP[0]
    assert frame.pose_at_zero[3:] != (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    again = read_model(json.loads(json.dumps(dump(model.model_copy(update={"frames": (frame,)})))))
    assert again.frame("tool.tcp").pose_at_zero == flat


def test_a_coupled_gripper_follows_a_nonzero_command():
    model = read_model(json.loads(json.dumps(dump(read_urdf(UNKNOWNS)))))
    poses = tree(model).world_at({"finger_a": 0.03})
    # finger_a moves along +x of its frame by 0.03; finger_b follows at 0.5 along -y.
    a, b = poses["finger_a"][1], poses["finger_b"][1]
    assert math.isclose(a[0], 0.03, abs_tol=1e-15) and math.isclose(a[1], 0.01, abs_tol=1e-15)
    assert math.isclose(b[1], -0.01 - 0.015, abs_tol=1e-15)  # follows at 0.5, offset 0
    assert math.isclose(b[0], 0.0, abs_tol=1e-15)
    at_zero = tree(model).world_at({})
    assert at_zero["finger_b"][1][1] == -0.01


def test_a_loop_closure_is_a_relation_not_a_tree_edge():
    model = read_urdf(LOOP)
    (relation,) = model.relations
    assert relation.model_dump(exclude={"trace"}) == {
        "id": "loop_closure:bc", "kind": "loop_closure", "joint": "bc", "parent": "b",
        "child": "c", "tree_joint": "ac"}
    assert {j.name for j in model.joints} == {"ab", "ac", "bc"}  # 1.0 readers see the same
    assert {j.name for j in model.tree_joints()} == {"ab", "ac"}
    assert tree(model).parent_joint["c"].name == "ac"
    assert model.unsupported[0].code == "KINEMATIC_LOOP_UNSUPPORTED"  # still reported
    again = read_model(json.loads(json.dumps(dump(model))))
    assert again.relations == model.relations and again == model


def test_a_target_that_cannot_hold_a_loop_refuses_it_by_joint():
    model = read_model(json.loads(json.dumps(dump(read_urdf(LOOP)))))
    registry = default_registry()
    strict = registry.preflight(model, "urdf", strict=True)
    blocked = [d for d in strict.blocked if d.observed == "kinematic.closed_loop"]
    assert [(d.code, d.entity) for d in blocked] == [("TARGET_FEATURE_UNSUPPORTED", "bc")]
    loose = registry.preflight(model, "urdf", strict=False)
    (loss,) = [x for x in loose.losses if x.feature == "kinematic.closed_loop"]
    assert (loss.kind, loss.source_entities, loss.count) == ("unsupported", ("bc",), 1)


def test_a_legacy_loop_without_relations_still_names_the_link():
    model = read_urdf(LOOP)
    legacy = model.model_copy(update={"relations": ()})
    loss = [x for x in default_registry().preflight(legacy, "urdf", strict=False).losses
            if x.feature == "kinematic.closed_loop"]
    assert loss[0].source_entities == ("c",)


@pytest.mark.parametrize("role, value, expected", [
    ("joint", "nowhere", "joint"), ("tree_joint", "nowhere", "joint"),
    ("parent", "nowhere", "link"), ("child", "nowhere", "link")])
def test_a_relation_to_a_missing_entity_is_refused_with_its_path(role, value, expected):
    document = dump(read_urdf(LOOP))
    document["relations"][0][role] = value
    with pytest.raises(DiagnosticError) as error:
        read_model(document)
    found = [d for d in error.value.diagnostics if d.code == "MODEL_RELATION_ENTITY_MISSING"]
    assert [(d.path, d.observed, d.expected, d.entity) for d in found] == [
        (f"relations[0].{role}", value, expected, "loop_closure:bc")]


def test_a_relation_that_disagrees_with_its_joint_is_refused():
    document = dump(read_urdf(LOOP))
    document["relations"][0]["parent"] = "a"
    with pytest.raises(DiagnosticError) as error:
        read_model(document)
    assert [(d.code, d.path) for d in error.value.diagnostics] == [
        ("MODEL_RELATION_MISMATCH", "relations[0].joint")]
    document = dump(read_urdf(LOOP))
    document["relations"].append(document["relations"][0])
    with pytest.raises(DiagnosticError) as error:
        read_model(document)
    assert [(d.code, d.path) for d in error.value.diagnostics] == [
        ("MODEL_RELATION_DUPLICATE", "relations[1].id")]


def test_identities_cover_the_closing_joint_and_the_unknowns():
    moved = LOOP.replace('<joint name="bc" type="fixed">',
                         '<joint name="bc" type="fixed"><origin xyz="0 0 0.001"/>')
    assert read_urdf(moved).identity.urdf_sha256 != read_urdf(LOOP).identity.urdf_sha256
    given = UNKNOWNS.replace('<inertia ixx', '<mass value="0.4"/><inertia ixx')
    assert read_urdf(given).identity.urdf_sha256 != read_urdf(UNKNOWNS).identity.urdf_sha256


def test_the_rerun_keys_of_a_model_without_unknowns_are_those_of_1_0():
    """A stored rerun record binds to the dynamics key of each link: 1.1 must not move it."""
    from rdsa.changes.plan import model_graph
    from rdsa.contracts.evidence import digest_of
    legacy = json.loads(LEGACY.read_text(encoding="utf-8"))
    nodes, _ = model_graph(read_model(legacy))
    body = next(n for n in nodes if n.key == "link:body")
    inertial = next(link for link in legacy["links"] if link["name"] == "body")["inertial"]
    assert body.identities["dynamics"] == digest_of(inertial)
    unknown, _ = model_graph(read_urdf(UNKNOWNS))
    known, _ = model_graph(read_urdf(UNKNOWNS.replace(
        '<inertia ixx="0.001"', '<mass value="0"/><inertia ixy="0" ixz="0" iyz="0" ixx="0.001"')))
    key = "link:body"
    assert next(n for n in unknown if n.key == key).identities["dynamics"] != next(
        n for n in known if n.key == key).identities["dynamics"]


def test_damping_changes_the_rerun_key_of_its_joint_only():
    from rdsa.changes.plan import model_graph
    damped = UNKNOWNS.replace('<limit lower="0" upper="0.04"/></joint>',
                              '<limit lower="0" upper="0.04"/><dynamics damping="0.7"/></joint>',
                              1)
    keys = {n.key: n.identities for n in model_graph(read_urdf(UNKNOWNS))[0]}
    other = {n.key: n.identities for n in model_graph(read_urdf(damped))[0]}
    assert [k for k in keys if keys[k] != other[k]] == ["joint:finger_a"]
