"""Grippers and tools (#296). Needs no ROS.

Expected gaps and poses are written out by hand. The shared cases go to
frontend/src/__tests__/gripperCases.json (RDSA_WRITE_CASES=1) for frontend/src/gripper.ts.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

import pytest
from rdsa.authoring import gripper as G
from rdsa.authoring.explicit import retain_closed_chain
from rdsa.authoring.frames import (
    angle_between,
    frame_pose,
    from_transform,
    position,
    rotation,
    times,
    translation,
)
from rdsa.contracts import definition as D
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.contracts.spec import Transform

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "frontend" / "src" / "__tests__" / "gripperCases.json"
TCP = Transform(translation_m=(0.0, 0.0, 0.15), rpy_rad=(0.0, 0.0, 0.0))


def codes(found) -> list[list[str | None]]:
    return [[d.code, d.path] for d in found]


def jaws(convention: G.AxisConvention = "mirrored", **change) -> D.RobotDefinition:
    arguments = {"closed_gap_m": 0.0, "open_gap_m": 0.085, "pad_height_m": 0.12,
                 "palm_to_tcp": TCP, "axis_convention": convention} | change
    definition, found = G.parallel_jaws("jaws_85", **arguments)
    assert definition is not None, codes(found)
    return definition


@pytest.mark.parametrize("convention", ["mirrored", "shared"])
@pytest.mark.parametrize("aperture, each", [(0.0, 0.0), (0.0425, 0.02125), (0.085, 0.0425)])
def test_85_mm_jaws_move_each_jaw_42_5_mm(convention, aperture, each):
    definition = jaws(convention)
    q = G.command_values(definition, aperture)
    assert q == {"finger_left_joint": pytest.approx(each, abs=1e-15)}
    assert G.pad_gap(definition, q) == pytest.approx(aperture, abs=1e-15)
    left = position(frame_pose(definition, "pad_left", q))
    right = position(frame_pose(definition, "pad_right", q))
    # By hand: the pads sit 120 mm up, on either side of z, each `each` from the middle.
    assert left == pytest.approx((0.0, each, 0.12), abs=1e-15)
    assert right == pytest.approx((0.0, -each, 0.12), abs=1e-15)
    assert G.check(definition) == []


def test_a_reversed_finger_closes_while_the_other_opens():
    definition = jaws()
    document = definition.dump()
    document["joints"][1]["axis"] = [0.0, 1.0, 0.0]  # mirrored multiplier with a shared axis
    reversed_, _ = D.validate(document)
    assert reversed_ is not None
    q = G.command_values(reversed_, 0.085)
    assert position(frame_pose(reversed_, "pad_right", q))[1] == pytest.approx(0.0425)
    assert G.pad_gap(reversed_, q) == pytest.approx(0.0, abs=1e-15)  # both went the same way


def test_a_nonzero_closed_gap_starts_the_travel_there():
    definition = jaws(closed_gap_m=0.01, open_gap_m=0.05)
    assert definition.joint("finger_left_joint").limit.upper == pytest.approx(0.02)  # type: ignore
    assert G.pad_gap(definition, G.command_values(definition, 0.03)) == pytest.approx(0.03)


@pytest.mark.parametrize("convention", ["mirrored", "shared"])
@pytest.mark.parametrize("angle", [0.1, 0.35, 0.6])
def test_angular_jaws_open_by_the_sine_of_their_angle(convention, angle):
    definition, found = G.angular_jaws(
        "angular", pivot_offset_m=0.02, pivot_height_m=0.05, finger_length_m=0.06,
        closed_angle_rad=0.1, open_angle_rad=0.6, palm_to_tcp=TCP, axis_convention=convention)
    assert definition is not None, codes(found)
    q = G.command_values(definition, angle)
    assert q == {"finger_left_joint": pytest.approx(angle - 0.1)}
    # By hand: each pad is 0.02 + 0.06 sin(angle) from the middle, 0.05 + 0.06 cos(angle) up.
    assert G.pad_gap(definition, q) == pytest.approx(2 * (0.02 + 0.06 * math.sin(angle)))
    assert position(frame_pose(definition, "pad_right", q)) == pytest.approx(
        (0.0, -(0.02 + 0.06 * math.sin(angle)), 0.05 + 0.06 * math.cos(angle)), abs=1e-15)


def test_a_rotated_spacer_moves_the_tcp_exactly_once():
    spacer = Transform(translation_m=(0.0, 0.0, 0.015), rpy_rad=(0.0, 0.0, math.pi / 2))
    plain, with_spacer = jaws(), jaws(adapter=spacer)
    before = G.tcp_from_mount(plain)
    after = G.tcp_from_mount(with_spacer)
    expected = times(from_transform(spacer), before)  # once: spacer, then the palm's TCP
    assert position(after) == pytest.approx(position(expected), abs=1e-15)
    assert angle_between(after, expected) == pytest.approx(0.0, abs=1e-12)
    assert position(after) == pytest.approx((0.0, 0.0, 0.165), abs=1e-15)
    twice = times(from_transform(spacer), expected)
    assert math.dist(position(after), position(twice)) == pytest.approx(0.015)
    assert with_spacer.root == "adapter" and with_spacer.joint("adapter_joint").type == "fixed"  # type: ignore


def test_a_suction_cup_adds_no_moving_joint_and_keeps_force_unknown():
    cup, found = G.rigid_tool("cup", mount_to_tcp=Transform(translation_m=(0, 0, 0.08),
                                                             rpy_rad=(0, 0, 0)),
                              specifications={"payload_kg": 2.0})
    assert cup is not None and found == []
    assert [j for j in cup.joints if j.type != "fixed"] == []
    assert cup.end_effector.specifications.grasp_force_n is None  # type: ignore[union-attr]
    assert cup.end_effector.specifications.payload_kg == 2.0  # type: ignore[union-attr]
    assert D.readiness(cup, "urdf").status == "ready"
    assert position(G.tcp_from_mount(cup)) == (0.0, 0.0, 0.08)
    with pytest.raises(DiagnosticError) as raised:
        G.command_values(cup, 0.01)
    assert raised.value.diagnostics[0].code == "GRIPPER_NO_COMMAND"


def test_a_described_tool_with_unknown_force_is_kinematically_ready():
    definition = jaws()
    specifications = definition.end_effector.specifications  # type: ignore[union-attr]
    assert (specifications.stroke_m, specifications.grasp_force_n, specifications.payload_kg) \
        == (0.0425, None, None)
    assert D.readiness(definition, "kinematic").status == "ready"


def test_an_out_of_range_command_names_the_joint():
    with pytest.raises(DiagnosticError) as raised:
        G.command_values(jaws(), 0.09)
    found = raised.value.diagnostics[0]
    assert (found.code, found.entity, found.expected, found.unit) == \
        ("GRIPPER_COMMAND_OUT_OF_RANGE", "finger_left_joint", [0.0, 0.085], "m")


def test_inconsistent_travel_and_cyclic_mimics_are_refused():
    assert codes(G.parallel_jaws("bad", closed_gap_m=0.05, open_gap_m=0.04, pad_height_m=0.1,
                                 palm_to_tcp=TCP)[1]) == [["GRIPPER_INCONSISTENT_TRAVEL",
                                                          "open_gap_m"]]
    document = jaws().dump()
    document["joints"][0]["limit"]["upper"] = 0.05  # more than 42.5 mm
    definition, found = D.validate(document)
    assert definition is not None
    assert [[d.code, d.path, d.entity] for d in G.check(definition)] == [
        ["GRIPPER_INCONSISTENT_TRAVEL", "joints[0].limit", "finger_left_joint"],
        ["GRIPPER_COUPLING_LIMITS", "joints[1].limit", "finger_right_joint"]]
    cyclic = jaws().dump()
    cyclic["joints"][0]["coupling"] = {"joint": "finger_right_joint", "multiplier": 1}
    assert [[d.code, d.entity] for d in D.validate(cyclic)[1]] == [
        ["DEFINITION_COUPLING_CYCLE", "finger_left_joint"],
        ["DEFINITION_COUPLING_CYCLE", "finger_right_joint"],
        ["DEFINITION_COMMAND_JOINT", "finger_left_joint"],
        ["DEFINITION_STATE_COUPLED", "finger_left_joint"],
        ["DEFINITION_STATE_COUPLED", "finger_left_joint"]]
    state = jaws().dump()
    state["end_effector"]["states"]["open"]["finger_left_joint"] = 0.06
    assert [d.code for d in G.check(D.validate(state)[0])] == ["GRIPPER_STATE_OUT_OF_RANGE"]  # type: ignore


def test_references_of_the_tool_block_are_checked():
    document = jaws().dump()
    document["end_effector"]["contacts"] = ["pad_left", "pad_middle"]
    document["end_effector"]["states"]["half"] = {"finger_right_joint": 0.01}
    document["end_effector"]["reference_state"] = "ajar"
    assert codes(D.validate(document)[1]) == [
        ["DEFINITION_UNKNOWN_FRAME", "end_effector.contacts[1]"],
        ["DEFINITION_STATE_COUPLED", "end_effector.states.half.finger_right_joint"],
        ["DEFINITION_UNKNOWN_STATE", "end_effector.reference_state"]]


def test_a_closed_mechanism_is_kept_and_blocks_strict_targets():
    document = jaws().dump()
    document["links"].append({"id": "linkage"})
    document["joints"] += [
        {"id": "link_a", "type": "revolute", "parent": "finger_left", "child": "linkage",
         "origin": G.IDENT, "axis": [1, 0, 0]},
        {"id": "link_b", "type": "revolute", "parent": "finger_right", "child": "linkage",
         "origin": G.IDENT, "axis": [1, 0, 0]}]
    kept, found = retain_closed_chain(document)
    assert codes(found) == [["DEFINITION_CLOSED_CHAIN", "joints[3].child"]]
    definition = D.validate(kept)[0]
    assert definition is not None
    assert "DEFINITION_CLOSED_CHAIN" in [q.code for q in D.readiness(definition, "urdf").questions]
    assert [c["key"] for c in G.constraints(definition)] == ["joint.mimic",
                                                             "kinematic.closed_loop"]
    urdf = {"joint.*": "preserved", "kinematic.closed_loop": "unsupported"}
    assert [[d.code, d.entity] for d in G.unsupported(definition, urdf, "urdf")] == [
        ["TARGET_CONSTRAINT_UNSUPPORTED", "link_b"]]
    mjcf = {"joint.mimic": "approximated"}
    assert [d.severity for d in G.unsupported(definition, mjcf, "mjcf")] == ["warning", "error"]


def test_the_jaws_round_trip_and_rotate_their_tcp_with_the_palm():
    definition = jaws()
    again, found = D.validate(json.loads(D.to_json(definition)))
    assert again == definition and found == []
    assert D.identity(again) == D.identity(definition)
    turned = times(rotation((0, 0, 1), 0.3), translation(0, 0, 0.15))
    spacer = Transform(translation_m=(0, 0, 0), rpy_rad=(0, 0, 0.3))
    assert angle_between(G.tcp_from_mount(jaws(adapter=spacer)), turned) == \
        pytest.approx(0.0, abs=1e-12)


def cases() -> dict:
    out = []
    for name, definition in (("jaws_85", jaws()), ("jaws_shared", jaws("shared")),
                             ("angular", G.angular_jaws(
                                 "angular", pivot_offset_m=0.02, pivot_height_m=0.05,
                                 finger_length_m=0.06, closed_angle_rad=0.1,
                                 open_angle_rad=0.6, palm_to_tcp=TCP)[0])):
        assert definition is not None
        commands = []
        tool = definition.end_effector
        assert tool is not None and tool.command is not None
        for command in (tool.command.closed, (tool.command.closed + tool.command.open) / 2,  # type: ignore
                        tool.command.open, tool.command.open + 0.01):  # type: ignore[operator]
            try:
                commands.append({"command": command,
                                 "values": G.command_values(definition, command)})
            except DiagnosticError as error:
                commands.append({"command": command, "code": error.diagnostics[0].code,
                                 "entity": error.diagnostics[0].entity})
        out.append({"name": name, "definition": definition.dump(), "commands": commands})
    return {"grippers": out}


def test_the_shared_cases_are_current():
    text = json.dumps(cases(), indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        CASES.write_text(text, encoding="utf-8")
    assert CASES.read_text(encoding="utf-8") == text, \
        f"run RDSA_WRITE_CASES=1 pytest {Path(__file__).name} to write {CASES.name}"
