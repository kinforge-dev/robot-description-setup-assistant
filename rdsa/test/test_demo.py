"""The #300 demo robot in process: the same steps as tests/acceptance/authored_robot.py, the
reference poses at three joint vectors, and three faults that fail for distinct reasons with
the original inputs intact. The stdio run and the Jazzy TF check are in tests/acceptance."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import anyio
import pytest
from rdsa.api import Client
from rdsa.authoring import frames
from rdsa.project.store import ProjectStore
from rdsa.workspace.handles import HandleRegistry
from rdsa.workspace.roots import Workspace

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "acceptance"), str(ROOT / "tools")]
import authored_reference as R  # noqa: E402
import authored_robot as A  # noqa: E402
import demo_robot  # noqa: E402


def digests(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.fixture
def demo(tmp_path):
    source, work = tmp_path / "source", tmp_path / "work"
    demo_robot.write(source)
    work.mkdir()
    client = Client([ROOT / "rdsa_parts" / "catalog.yaml"], source, work)

    async def call(name, arguments):
        return client.call(name, arguments).model_dump(mode="json")

    return client, call, source, work


def authored(demo) -> dict:
    client, call, source, _work = demo
    return anyio.run(A.authoring, call, source)


def definition(demo, component: str):
    _client, _call, source, work = demo
    return ProjectStore(Workspace(source, work)).open("demo").head.components[component]


def references(vector_names=tuple(R.VECTORS)) -> list[frames.Reference]:
    out = []
    for name in vector_names:
        vector, _opening = R.VECTORS[name]
        q = {f"j{i + 1}": v for i, v in enumerate(vector)}
        out.append(frames.Reference(q=q, frame="flange", position=tuple(
            R.poses(vector, 0.0)["flange"]), label=name))  # type: ignore[arg-type]
    return out


def test_the_demo_is_authored_with_one_question_and_delivered(demo):
    _client, call, source, work = demo
    before = digests(source)
    authoring = authored(demo)
    assert authoring["question"]["field"] == A.WITHHELD
    delivery = anyio.run(A.delivery, call)
    assert delivery["urdf_bundle"]["status"] == "pass"
    assert delivery["ros2_description"]["status"] == "pass"  # generated reads files only (#501)
    tcp = delivery["frames"]["gripper.tcp"]
    assert tcp == pytest.approx(R.poses([0.0] * 6, 0.0)["tcp"], abs=1e-12)
    assert digests(source) == before  # the inputs are never written


def test_the_arm_matches_the_reference_at_three_joint_vectors(demo):
    authored(demo)
    check = frames.check_references(definition(demo, "demo_arm"), references(),
                                    position_m=R.TOLERANCE_M)
    assert check.status == "pass", check


def test_an_inverted_axis_fails_the_reference_poses(demo):
    _client, call, source, _work = demo
    before = digests(source)
    revision = authored(demo)["revision"]
    answer = anyio.run(call, "edit_draft", {"project": "demo", "expected_revision": revision,
                                            "edits": [{"op": "set", "path":
                                                       "demo_arm/joints/j2/axis",
                                                       "value": [0, 0, -1]}]})
    assert answer["status"] == "ok"
    check = frames.check_references(definition(demo, "demo_arm"), references(("reach",)),
                                    position_m=R.TOLERANCE_M)
    assert check.status == "fail"
    assert {d.code for d in check.diagnostics} == {"KINEMATIC_POSE_MISMATCH"}
    assert digests(source) == before


def test_a_missing_collision_mesh_blocks_approval(demo):
    _client, call, source, _work = demo
    authored(demo)
    (source / "gripper" / "meshes" / "finger.obj").unlink()
    before = digests(source)
    refused = anyio.run(call, "finalize_draft", {"project": "demo", "component": "demo_jaws",
                                                 "folder": "gripper"})
    assert refused["status"] == "blocked"
    assert refused["diagnostics"][0]["code"] == "WORKSPACE_PATH_MISSING"
    assert "finger.obj" in str(refused["diagnostics"][0])
    assert digests(source) == before


def test_an_expired_handle_is_refused(demo):
    client, call, _source, _work = demo
    authored(demo)
    now = [0.0]
    client.context.handles = HandleRegistry(ttl_s=60.0, clock=lambda: now[0])
    final = anyio.run(call, "finalize_draft", {"project": "demo", "component": "demo_arm",
                                               "folder": "arm"})
    now[0] = 61.0
    refused = anyio.run(call, "resolve_assembly", {"spec": {"id": "cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": final["result"]["handle"]},
         "transform": A.ZERO}]}})
    assert refused["status"] == "blocked"
    assert refused["diagnostics"][0]["code"] == "HANDLE_EXPIRED"
