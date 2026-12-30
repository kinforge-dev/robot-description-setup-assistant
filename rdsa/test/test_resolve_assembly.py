"""resolve_assembly (#243): handles, blocked candidates, questions and stale models. Without ROS,
with the stand-in URDF of test_resolve; test_resolve_assembly_ros.py does it with xacro."""
from __future__ import annotations

import json
import math

import pytest
from rdsa.mcp import server
from rdsa.mcp.tools import TOOLS, Context
from rdsa.service import Service
from rdsa.workspace.handles import HandleRegistry
from test_resolve import DIGESTS, EXPANDED
from test_service import fake_expand, revision
from test_spec import REQUEST


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def digests():
    return dict(DIGESTS)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def context(parts_catalog, digests, clock) -> Context:
    service = Service(parts_catalog, expand=fake_expand, revision=revision,
                      digests=lambda _urdf: dict(digests), installed=lambda _p: None)
    found = Context(load_catalog=lambda: parts_catalog,
                    handles=HandleRegistry(ttl_s=60, clock=clock))
    found._service = service
    return found


def resolve(context: Context, **arguments):
    return server.call(context, TOOLS["resolve_assembly"], arguments)


def spec(**task) -> dict:
    data = json.loads(json.dumps(REQUEST))
    data["task"] = task
    return data


def test_resolves_with_a_handle_and_the_service_pose(context):
    answer = resolve(context, spec=spec())
    assert answer.status == "ok", answer.diagnostics
    result = answer.result
    assert result.handle and result.handle.startswith("model_")
    model, shown = context.service().resolve(spec())
    assert result.model_revision == model.identity.model_revision == revision(EXPANDED)
    tcp = next(f for f in result.frames if f.name == "gripper.tcp")
    expected = model.frame("gripper.tcp").pose_at_zero
    assert tcp.xyz_m == pytest.approx(expected[:3], abs=1e-12)
    # yaw of pi/2 at full precision, not the 1.5708 of the xacro text
    arm = next(p for p in result.parts if p.instance == "arm")
    assert arm.rpy_rad[2] == pytest.approx(math.pi / 2, abs=1e-15)
    assert arm.parent == "pedestal.flange" and arm.translation_m == (0.1, 0.0, 0.0)
    assert [p.part for p in result.parts] == ["pedestal_large", "ur10e", "robotiq_2f85"]
    assert "handle model_" in answer.summary and "TCP at" in answer.summary
    assert context.resolution(result.handle).model == model


def test_a_blocked_task_is_shown_without_a_handle(context):
    answer = resolve(context, spec=spec(workpiece_mass_kg=10))
    assert answer.status == "blocked"
    assert [d.code for d in answer.diagnostics] == ["GRIPPER_PAYLOAD_EXCEEDED"]
    assert answer.result.handle is None and answer.result.expires_in_s is None
    assert {c.id: c.status for c in answer.result.checks}["gripper_payload"] == "fail"
    assert answer.result.frames  # the candidate can still be inspected
    assert server._result(answer).is_error


def test_an_unclear_load_asks_then_both_answers_work(context):
    asked = resolve(context, spec=spec(), payload_kg=10)
    assert asked.status == "needs_input" and asked.result is None
    assert asked.needs.field == "payload_meaning"
    assert asked.needs.options == ["rated_payload", "workpiece_mass"]
    assert not server._result(asked).is_error
    workpiece = resolve(context, spec=spec(), payload_kg=10, payload_meaning="workpiece_mass")
    assert workpiece.status == "blocked" and workpiece.result.handle is None
    rating = resolve(context, spec=spec(), payload_kg=10, payload_meaning="rated_payload")
    assert rating.status == "ok" and rating.result.handle
    checks = {c.id: c.status for c in rating.result.checks}
    assert checks["rated_payload"] == "pass"
    assert checks["arm_payload"] == "unknown"  # no object, no claim
    conflict = resolve(context, spec=spec(workpiece_mass_kg=3), payload_kg=10,
                       payload_meaning="workpiece_mass")
    assert conflict.status == "blocked" and conflict.diagnostics[0].code == "TASK_CONFLICT"


def with_instance(index: int, **change) -> dict:
    data = spec()
    data["instances"][index].update(change)
    return data


@pytest.mark.parametrize("data, status, code, path", [
    (with_instance(1, source={"kind": "catalog", "part": "ur99"}), "blocked",
     "PART_NOT_FOUND", None),
    (with_instance(2, source={"kind": "catalog", "part": "ur10"}), "blocked",
     "SPEC_UNSUPPORTED_COMBINATION", None),
    (with_instance(1, transform={"translation_m": [1e999, 0, 0], "rpy_rad": [0, 0, 0]}),
     "blocked", "SPEC_NOT_FINITE", "instances[1].transform.translation_m[0]"),
    ({**spec(), "version": "2.0"}, "blocked", "SPEC_UNSUPPORTED_VERSION", "version"),
    (with_instance(1, source={"kind": "local", "handle": "h_1"}), "blocked",
     "HANDLE_UNKNOWN", "instances[1].source.handle"),
])
def test_each_refusal_has_its_own_code(context, data, status, code, path):
    answer = resolve(context, spec=data)
    assert (answer.status, answer.diagnostics[0].code) == (status, code), answer.diagnostics
    if path:
        assert answer.diagnostics[0].path == path
    assert answer.result is None


def test_a_missing_collision_mesh_gives_no_handle(context, digests):
    digests["package://ur_description/meshes/ur10e/collision/base.stl"] = None
    answer = resolve(context, spec=spec())
    assert answer.status == "error"
    missing = answer.diagnostics[0]
    assert (missing.code, missing.role, missing.category) == \
        ("MESH_MISSING", "collision mesh of base_link_inertia", "artifact")
    assert missing.entity.endswith("collision/base.stl")
    assert answer.result.handle is None and answer.result.counts.meshes_unread == 1


def test_a_changed_mesh_makes_the_handle_stale(context, digests):
    handle = resolve(context, spec=spec()).result.handle
    digests["package://ur_description/meshes/ur10e/visual/base.dae"] = "3" * 64
    with pytest.raises(Exception) as stale:
        context.resolution(handle)
    assert stale.value.diagnostics[0].code == "HANDLE_STALE"
    assert stale.value.diagnostics[0].expected == "1" * 64
    with pytest.raises(Exception) as gone:  # dropped, not silently refreshed
        context.resolution(handle)
    assert gone.value.diagnostics[0].code == "HANDLE_UNKNOWN"


def test_a_changed_source_commit_makes_the_handle_stale(context):
    class Source:
        repository = "https://example.com/r"
        commit = "a" * 40

    service = context.service()
    service.sources = lambda _package: Source()
    handle = resolve(context, spec=spec()).result.handle
    Source.commit = "b" * 40
    with pytest.raises(Exception) as stale:
        context.resolution(handle)
    assert {d.role for d in stale.value.diagnostics} == {"source"}


def test_expired_and_foreign_handles(context, clock):
    handle = resolve(context, spec=spec()).result.handle
    other = Context(load_catalog=context.load_catalog, handles=context.handles)
    other._service = context.service()
    with pytest.raises(Exception) as foreign:
        other.resolution(handle)
    assert foreign.value.diagnostics[0].code == "HANDLE_FOREIGN"
    clock.now = 61
    with pytest.raises(Exception) as expired:
        context.resolution(handle)
    assert expired.value.diagnostics[0].code == "HANDLE_EXPIRED"
    again = resolve(context, spec=spec())  # a failed use does not stop a new resolution
    assert again.status == "ok" and again.result.handle != handle


def test_answers_stay_small_and_hold_no_files(context):
    answer = resolve(context, spec=spec())
    text = json.dumps(server._result(answer).structured_content)
    assert len(text) < 20_000
    assert "<robot" not in text and "<mesh" not in text
