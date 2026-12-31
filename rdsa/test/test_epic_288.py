"""#288's integration acceptance in one run: import an assembly with repeated occurrences and a
conflicting mass table, resolve the conflict, confirm the joint and show exactly which claims
still require measurement.

The assembly is fixtures/cad/gripper.step (#308): a palm and two fingers that are two
occurrences of one finger part. The joints come from geometry (#309) and are confirmed by a
person; the masses come from two tables that disagree (#306, #420) and are decided by a person.
Nothing is invented: the palm's mass stays undecided and every approved value stays a document's
claim, not a measurement.

It needs the optional STEP reader (pip install -r rdsa/requirements-step.txt). Without it the
test skips, except where RDSA_REQUIRE_STEP is set: the CI step that installs the reader sets it,
so there a missing reader fails instead of skipping.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from rdsa.api import Client
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.geometry import axes, formats, step
from rdsa.workspace import Workspace

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "rdsa_parts" / "catalog.yaml"
FIXTURE = Path(__file__).parent / "fixtures" / "cad" / "gripper.step"
MAPPING = {"component_column": "component", "property_column": "property",
           "value_column": "value", "unit_column": "unit", "qualifier_column": "qualifier",
           "text_column": "printed"}
# Two tables of the same gripper. The supplier's catalogue and a CAD export disagree on the
# finger, which the assembly holds twice; only the supplier gives the palm.
SUPPLIER = """component,property,value,unit,qualifier,printed
gripper,links.palm.inertial.mass_kg,0.42,kg,nominal,0.42 kg
gripper,links.finger_left.inertial.mass_kg,0.050,kg,nominal,50 g
gripper,links.finger_right.inertial.mass_kg,0.050,kg,nominal,50 g
"""
CAD = """component,property,value,unit,qualifier,printed
gripper,links.finger_left.inertial.mass_kg,0.062,kg,nominal,62 g
gripper,links.finger_right.inertial.mass_kg,0.062,kg,nominal,62 g
"""
FINGERS = ("finger_left", "finger_right")


def mass(link: str) -> str:
    return f"links.{link}.inertial.mass_kg"


@pytest.fixture
def folders(tmp_path):
    state = formats.reader_state()
    if state.state != "ready":
        if os.environ.get("RDSA_REQUIRE_STEP"):
            pytest.fail(f"RDSA_REQUIRE_STEP is set but the optional STEP reader is {state.state}: "
                        f"{state.detail}")
        pytest.skip("the optional STEP reader is not installed")
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    inputs.mkdir()
    outputs.mkdir()
    shutil.copy(FIXTURE, inputs / "gripper.step")
    (inputs / "supplier-masses.csv").write_text(SUPPLIER, encoding="utf-8")
    (inputs / "cad-masses.csv").write_text(CAD, encoding="utf-8")
    return inputs, outputs


def confirmed_joints(inputs: Path, outputs: Path) -> list[dict]:
    """The assembly's parts as links, and the joints a person confirms from the suggestions."""
    result, meshes = step.import_step(Workspace(inputs, outputs), "gripper.step")
    # Repeated occurrences: the two fingers are one part placed twice.
    by_name = {o.name: o for o in result.occurrences}
    assert by_name["finger_left"].definition == by_name["finger_right"].definition
    assert by_name["finger_left"].path != by_name["finger_right"].path
    # Each occurrence is a rigid candidate of its own until a person joins them.
    assert len(step.candidates(result)) == 3

    links = {o.path: ("palm" if o.name == "palm_1" else o.name) for o in result.occurrences}
    longest_first = sorted(links, key=len, reverse=True)

    def named(text: str) -> str:
        for path in longest_first:
            text = text.replace(path, links[path])
        return text

    bodies, features = axes.from_import(result, meshes)
    bodies = [b.model_copy(update={"id": named(b.id)}) for b in bodies]
    features = [f.model_copy(update={"id": named(f.id), "body": named(f.body)})
                for f in features]
    found = axes.suggest(bodies, features)
    assert sorted(c.bodies for c in found.candidates) == [("finger_left", "palm"),
                                                          ("finger_right", "palm")]
    assert {c.kind for c in found.candidates} == {"mount"}

    joints = []
    for candidate in found.candidates:
        child = next(b for b in candidate.bodies if b != "palm")
        # Mount evidence supports a fixed joint only: a sliding finger is not inferred.
        with pytest.raises(DiagnosticError):
            axes.confirm(found, candidate.id, joint_id=f"{child}_slide", joint_type="prismatic",
                         parent="palm", child=child, sign=1, zero_at_reference=True,
                         lower=0.0, upper=0.02)
        # The palm's frame is taken as the assembly's frame (parent_origin zero).
        joint = axes.confirm(found, candidate.id, joint_id=f"{child}_mount", joint_type="fixed",
                             parent="palm", child=child, sign=1, zero_at_reference=True)
        assert joint.extensions[axes.AXIS_EVIDENCE]["candidate"] == candidate.id
        joints.append(joint.model_dump(mode="json", exclude_none=True))
    return joints


def test_import_resolve_confirm_and_list_what_still_needs_measuring(folders):
    inputs, outputs = folders
    joints = confirmed_joints(inputs, outputs)

    client = Client([CATALOG], inputs, outputs)
    assert client.call("create_draft", {"project": "tool", "id": "tool"}).status == "ok"
    gripper = {"schema": "rdsa.robot-definition", "version": "1.0", "id": "gripper",
               "kind": "end_effector", "root": "palm",
               "links": [{"id": "palm"}, *({"id": f} for f in FINGERS)], "joints": joints}
    made = client.call("edit_draft", {"project": "tool", "expected_revision": 1, "edits": [
        {"op": "create", "path": "gripper", "value": gripper}]})
    assert made.status == "ok", made.diagnostics

    for name, title in (("supplier-masses.csv", "supplier"), ("cad-masses.csv", "cad_export")):
        table = client.call("import_engineering_table", {
            "project": "tool", "file": name, "mapping": MAPPING, "id": title, "name": title})
        assert table.status == "ok", table.diagnostics

    def review():
        answer = client.call("datasheet_review", {"project": "tool", "component": "gripper"})
        assert answer.status == "ok", answer.diagnostics
        return answer.result

    before = review()
    assert before.revision == 2  # imports write evidence, not the model
    assert [d.code for d in before.conflicts] == ["DATASHEET_VALUES_DISAGREE"] * 2
    proposals = {(p.property, p.document): p for p in before.proposals}
    for finger in FINGERS:
        supplier, cad = proposals[(mass(finger), "supplier")], proposals[(mass(finger),
                                                                         "cad_export")]
        assert (supplier.value, cad.value) == (0.05, 0.062)
        assert cad.id in supplier.conflicts and supplier.id in cad.conflicts
    claims = {(c.property, c.reason) for c in before.open_claims}
    assert claims == {(mass("palm"), "undecided"),
                      *((mass(f), "in_conflict") for f in FINGERS)}

    # Resolve: the supplier's finger mass governs for both occurrences; the palm stays open.
    decisions = []
    for finger in FINGERS:
        decisions.append({"proposal": proposals[(mass(finger), "supplier")].id,
                          "action": "approve",
                          "supersedes": [proposals[(mass(finger), "cad_export")].id],
                          "note": "the supplier's catalogue governs; CAD density is assumed"})
    decided = client.call("decide_datasheet_values", {
        "project": "tool", "component": "gripper", "expected_revision": 2,
        "review_sequence": before.sequence, "by": "Shah", "decisions": decisions})
    assert decided.status == "ok", decided.diagnostics
    assert decided.result.revision == 3
    assert sorted(decided.result.changed) == sorted(mass(f) for f in FINGERS)

    opened = client.call("open_draft", {"project": "tool"})
    assert opened.result.revision == 3
    from rdsa.project.store import ProjectStore

    definition = ProjectStore(Workspace(inputs, outputs)).open("tool").head.components["gripper"]
    for finger in FINGERS:
        assert definition.link(finger).inertial.mass_kg == 0.05
        joint = next(j for j in definition.joints if j.child == finger)
        assert joint.type == "fixed" and axes.AXIS_EVIDENCE in joint.extensions
    assert definition.link("palm").inertial is None  # undecided: nothing written

    # What still needs a person or a measurement, exactly.
    after = review()
    assert after.conflicts == []
    assert {(c.property, c.reason) for c in after.open_claims} == {
        (mass("palm"), "undecided"), *((mass(f), "not_measured") for f in FINGERS)}
