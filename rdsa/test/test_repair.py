"""Reviewable repairs (#250): a package with one repairable mesh reference and one missing
inertial. Plan, review, reject, apply to a copy, check again, and the races around it."""
from __future__ import annotations

import importlib
import threading
from pathlib import Path

import pytest
from local_fixtures import ARM, arm_package, stl, write
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.mcp import server
from rdsa.mcp.tools import TOOLS, Context
from rdsa.repair import ApplyInput, PlanInput, apply, plan
from rdsa.workspace import Workspace
from test_workspace import snapshot

apply_module = importlib.import_module("rdsa.repair.apply")

# The visual mesh of my_base names a folder "mesh" that is called "meshes", and my_link_2 has
# no inertial.
MOVED = "package://my_arm/mesh/visual/base.stl"
BROKEN = ARM.replace("package://my_arm/meshes/visual/base.stl", MOVED).replace(
    '<inertial><origin xyz="0 0 0.05" rpy="0 0 0"/><mass value="1.5"/>'
    '<inertia ixx="0.01" ixy="0" ixz="0" iyy="0.01" iyz="0" izz="0.005"/></inertial>', "")
INERTIAL = {"mass_kg": 1.5, "inertia": [0.01, 0, 0, 0.01, 0, 0.005],
            "origin_xyz_m": [0, 0, 0.15], "source": "CAD export of link 2"}


@pytest.fixture
def folders(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    arm_package(inputs / "my_arm", BROKEN)
    outputs.mkdir()
    return inputs, outputs


@pytest.fixture
def workspace(folders) -> Workspace:
    return Workspace(*folders)


def make(workspace, **more):
    found, report = plan(workspace, PlanInput(path="my_arm", target="mujoco", **more))
    assert found is not None
    return found, report


def test_the_plan_maps_the_one_mesh_and_asks_for_the_inertial(workspace, folders):
    before = snapshot(folders[0])
    found, report = make(workspace)
    assert [(e.kind, e.before, e.after, e.confidence) for e in found.edits] == [
        ("set_mesh", MOVED, "package://my_arm/meshes/visual/base.stl", "unambiguous")]
    edit = found.edits[0]
    assert [found.diagnostics[k].split(":")[0] for k in edit.addresses] == ["MESH_MISSING"]
    assert [n.field for n in found.needs] == ["inertials[my_link_2]"]
    assert "-" in found.diff and '+<?xml' not in found.diff
    assert f"-{BROKEN.splitlines()[1][:20]}" in found.diff
    assert found.input_digest == report.input_digest and found.id.startswith("sha256:")
    # Planning reads only.
    assert snapshot(folders[0]) == before and not any(folders[1].iterdir())


def test_apply_removes_only_the_planned_finding_and_keeps_the_rest_visible(workspace, folders):
    before = snapshot(folders[0])
    found, _report = make(workspace)
    result = apply(workspace, found, ApplyInput(plan="x", decision="apply",
                                                output_name="my_arm_repaired"))
    assert result.status == "residual" and result.path == "my_arm_repaired"
    assert [f.id for f in result.removed] == list(found.edits[0].addresses)
    assert {f.code for f in result.remaining} >= {"INERTIAL_MISSING"}
    assert result.new == [] and result.not_removed == []
    assert result.comparison.status == "pass"
    assert result.comparison.planned == [
        f"links my_base visual mesh: {MOVED} -> package://my_arm/meshes/visual/base.stl"]
    # MuJoCo is not run: the verification is incomplete, never passed.
    assert result.verification == "incomplete" and "runtime.mujoco" in result.not_run
    copy = folders[1] / "my_arm_repaired"
    assert "package://my_arm/meshes/visual/base.stl" in (copy / "urdf/my_arm.urdf").read_text()
    assert (copy / "meshes/visual/base.stl").read_bytes() == stl(0.2, 0.2, 0.2)
    assert snapshot(folders[0]) == before  # the original, byte for byte


def test_given_inertial_values_are_written_as_given(workspace, folders):
    found, _report = make(workspace, inertials={"my_link_2": INERTIAL})
    assert [e.kind for e in found.edits] == ["set_mesh", "set_inertial"]
    assert found.needs == ()
    result = apply(workspace, found, ApplyInput(plan="x", decision="apply", output_name="fixed"))
    assert result.status == "repaired", (result.remaining, result.new)
    assert {f.code for f in result.removed} == {"MESH_MISSING", "INERTIAL_MISSING"}
    assert result.verification == "incomplete"  # still: no simulator ran
    text = (folders[1] / "fixed/urdf/my_arm.urdf").read_text()
    assert '<mass value="1.5"/>' in text and 'origin xyz="0.0 0.0 0.15"' in text


def test_a_rejected_plan_writes_nothing(workspace, folders):
    before = snapshot(folders[0])
    found, _report = make(workspace)
    result = apply(workspace, found, ApplyInput(plan="x", decision="reject"))
    assert result.status == "rejected" and result.path is None
    assert snapshot(folders[0]) == before and not any(folders[1].iterdir())


def test_a_stale_plan_is_refused_and_writes_nothing(workspace, folders):
    found, _report = make(workspace)
    urdf = folders[0] / "my_arm" / "urdf" / "my_arm.urdf"
    urdf.write_text(urdf.read_text().replace('effort="50"', 'effort="51"'))
    before = snapshot(folders[0])
    with pytest.raises(DiagnosticError) as error:
        apply(workspace, found, ApplyInput(plan="x", decision="apply", output_name="out"))
    assert error.value.diagnostics[0].code == "REPAIR_PLAN_STALE"
    assert "nothing was written" in error.value.diagnostics[0].message
    assert snapshot(folders[0]) == before and not (folders[1] / "out").exists()


def test_a_source_that_changes_during_the_copy_publishes_nothing(workspace, folders,
                                                                 monkeypatch):
    found, _report = make(workspace)
    real = apply_module.shutil.copyfile
    mesh = folders[0] / "my_arm" / "meshes" / "collision" / "base.stl"

    def racing(source, target):
        if Path(source) == mesh.resolve() or Path(source) == mesh:
            mesh.write_bytes(stl(0.3, 0.3, 0.3))  # another program writes it now
        return real(source, target)

    monkeypatch.setattr(apply_module.shutil, "copyfile", racing)
    with pytest.raises(DiagnosticError) as error:
        apply(workspace, found, ApplyInput(plan="x", decision="apply", output_name="out"))
    assert error.value.diagnostics[0].code == "REPAIR_SOURCE_CHANGED"
    assert not (folders[1] / "out").exists()
    assert not list((folders[1] / ".rdsa-staging").glob("*/*")) \
        if (folders[1] / ".rdsa-staging").exists() else True


def test_a_cancelled_repair_publishes_nothing(workspace, folders):
    found, _report = make(workspace)
    stop = threading.Event()
    stop.set()
    with pytest.raises(DiagnosticError) as error:
        apply(workspace, found, ApplyInput(plan="x", decision="apply", output_name="out"),
              stop)
    assert error.value.diagnostics[0].code == "JOB_CANCELLED"
    assert not (folders[1] / "out").exists()


def test_a_change_outside_the_plan_fails_the_comparison(workspace, folders, monkeypatch):
    found, _report = make(workspace)
    real = apply_module.edited

    def too_much(text, edits, inertials):
        return real(text, edits, inertials).replace('xyz="0 0 0.4"', 'xyz="0 0 0.41"')

    monkeypatch.setattr(apply_module, "edited", too_much)
    with pytest.raises(DiagnosticError) as error:
        apply(workspace, found, ApplyInput(plan="x", decision="apply", output_name="out"))
    problem = error.value.diagnostics[0]
    assert problem.code == "REPAIR_UNPLANNED_CHANGE" and problem.category == "internal"
    assert any("my_joint_2" in line or "my_link_2 frame" in line for line in problem.observed)
    assert not (folders[1] / "out").exists()


def test_an_ambiguous_or_name_only_mesh_is_a_question(workspace, folders):
    # Two folders with visual/base.stl: two answers are none.
    write(folders[0] / "my_arm" / "old" / "visual" / "base.stl", stl(0.2, 0.2, 0.2))
    found, _report = make(workspace)
    assert found.edits == ()
    need = next(n for n in found.needs if n.field.startswith("mappings"))
    assert sorted(need.options) == ["meshes/visual/base.stl", "old/visual/base.stl"]
    chosen, _report = make(workspace, mappings={MOVED: "old/visual/base.stl"})
    assert chosen.edits[0].confidence == "user"
    assert chosen.edits[0].after == "package://my_arm/old/visual/base.stl"
    with pytest.raises(DiagnosticError) as error:
        make(workspace, mappings={MOVED: "urdf/my_arm.urdf"})
    assert error.value.diagnostics[0].code == "REPAIR_MAPPING_INVALID"


def test_a_name_only_match_is_never_applied_158(workspace, folders):
    urdf = folders[0] / "my_arm" / "urdf" / "my_arm.urdf"
    urdf.write_text(BROKEN.replace(MOVED, "package://my_arm/elsewhere/link_2.stl"))
    found, _report = make(workspace)
    assert all(e.before != "package://my_arm/elsewhere/link_2.stl" for e in found.edits)
    need = next(n for n in found.needs if "elsewhere" in n.field)
    assert "same name" in need.question


def test_impossible_inertial_values_are_refused(workspace):
    with pytest.raises(DiagnosticError) as error:
        make(workspace, inertials={"my_link_2": {**INERTIAL, "inertia": [1, 0, 0, 1, 0, 5]}})
    assert error.value.diagnostics[0].code == "REPAIR_VALUE_INVALID"


def test_repairs_are_bounded_per_input(workspace):
    found, _report = make(workspace)
    with pytest.raises(DiagnosticError) as error:
        apply(workspace, found, ApplyInput(plan="x", decision="apply", output_name="o"),
              attempts=3)
    assert error.value.diagnostics[0].code == "REPAIR_ATTEMPTS_EXCEEDED"


def test_plan_review_and_apply_as_an_agent_calls_them(folders, parts_catalog):
    context = Context(load_catalog=lambda: parts_catalog, inputs=folders[0],
                      outputs=folders[1])
    planned = server.call(context, TOOLS["plan_repair"], {"path": "my_arm",
                                                          "target": "mujoco"})
    assert planned.status == "ok" and planned.needs.field == "inertials[my_link_2]"
    handle = planned.result.handle
    applied = server.call(context, TOOLS["apply_repair"], {
        "plan": handle, "decision": "apply", "output_name": "copy"})
    assert applied.status == "ok", applied.diagnostics
    assert applied.result.status == "residual" and applied.result.verification == "incomplete"
    again = server.call(context, TOOLS["apply_repair"], {
        "plan": handle, "decision": "apply", "output_name": "copy2"})
    assert again.diagnostics[0].code == "HANDLE_UNKNOWN"  # a plan is applied once
    planned = server.call(context, TOOLS["plan_repair"], {"path": "my_arm"})
    rejected = server.call(context, TOOLS["apply_repair"], {"plan": planned.result.handle,
                                                            "decision": "reject"})
    assert rejected.result.status == "rejected"
    nothing = server.call(context, TOOLS["plan_repair"], {"path": "my_arm/urdf/nope.urdf"})
    assert nothing.status == "blocked"


def test_only_the_selected_edits_are_applied(workspace, folders):
    found, _report = make(workspace, inertials={"my_link_2": INERTIAL})
    result = apply(workspace, found, ApplyInput(plan="x", decision="apply", output_name="part",
                                                edits=["edit_1"]))
    assert result.applied == ["edit_1"] and result.status == "residual"
    assert {f.code for f in result.removed} == {"MESH_MISSING"}
    assert "INERTIAL_MISSING" in {f.code for f in result.remaining}
    assert "<mass value=\"1.5\"/>" not in (folders[1] / "part/urdf/my_arm.urdf").read_text()
    with pytest.raises(DiagnosticError) as error:
        apply(workspace, found, ApplyInput(plan="x", decision="apply", output_name="p2",
                                           edits=["edit_9"]))
    assert error.value.diagnostics[0].code == "ARGUMENT_INVALID"
