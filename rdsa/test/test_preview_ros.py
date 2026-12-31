"""render_preview (#244) on the real UR10e, Robotiq 2F-85 and 600 mm pedestal, with xacro and
their meshes, over a real stdio client. Needs ROS 2 and the packages, as CI's build-and-test
has them. Set RDSA_PREVIEW_PICTURES to a folder to keep the pictures."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("ament_index_python", reason="source ROS 2 to run this test")
np = pytest.importorskip("numpy")

from rdsa.catalog import Catalog  # noqa: E402
from rdsa.export import kinematics as fk  # noqa: E402
from rdsa.mcp import server  # noqa: E402
from rdsa.mcp.tools import TOOLS, Context  # noqa: E402
from test_preview import pixels  # noqa: E402
from test_spec import REQUEST, ident  # noqa: E402

FIXED = {"azimuth_deg": 40, "elevation_deg": 25, "target_m": (0.0, 0.5, 0.7),
         "distance_m": 4.0}


@pytest.fixture(scope="module")
def installed() -> Catalog:
    catalog = Catalog.installed()
    if not all(catalog.get(part) for part in ("ur10e", "robotiq_2f85", "pedestal_large")):
        pytest.skip("the UR, Robotiq and rdsa_parts packages are not installed")
    return catalog


@pytest.fixture
def context(installed) -> Context:
    return Context(load_catalog=lambda: installed)


def keep(name: str, png: bytes | None) -> None:
    folder = os.environ.get("RDSA_PREVIEW_PICTURES")
    if folder and png:
        Path(folder).mkdir(parents=True, exist_ok=True)
        Path(folder, f"{name}.png").write_bytes(png)


def changed(spec: dict, index: int, **transform) -> dict:
    data = json.loads(json.dumps(spec))
    data["instances"][index]["transform"] = ident(**transform)
    return data


def render(context: Context, spec: dict, name: str, **arguments):
    resolved = server.call(context, TOOLS["resolve_assembly"], {"spec": spec})
    assert resolved.status == "ok", resolved.diagnostics
    answer = server.call(context, TOOLS["render_preview"],
                         {"model": resolved.result.handle, **arguments})
    assert answer.status == "ok", answer.diagnostics
    keep(name, answer._png)
    return answer, context.resolution(resolved.result.handle)


def tcp_of(resolution, values) -> fk.Pose:
    """The TCP from the URDF text xacro wrote, independently of the model's own joints."""
    return fk.link_pose(resolution.urdf, resolution.model.frame("gripper.tcp").link, values)


def test_neutral_and_ninety_degrees_agree_with_the_urdf(context):
    zero, resolution = render(context, REQUEST, "1-neutral-0deg")
    bent, _ = render(context, REQUEST, "2-shoulder-and-elbow-90deg", angle_unit="deg",
                     joints={"shoulder_lift_joint": -90, "elbow_joint": 90})
    for answer in (zero, bent):
        out = answer.result
        assert out.status == "complete" and not out.missing, out.missing
        assert out.triangles["visual"] > 10_000
        expected = tcp_of(resolution, out.pose)
        # xacro writes 1.5708 for the arm's pi / 2: ~5 um at the tool
        assert fk.distance(out.tcp.xyz_m, expected.xyz) < 1e-5
        assert fk.angle_between(out.tcp.quat_xyzw, expected.quat) < 1e-4
    assert zero.result.tcp.xyz_m == pytest.approx(
        resolution.model.frame("gripper.tcp").pose_at_zero[:3], abs=1e-12)
    # The bend lifts the TCP: the forearm points up instead of out.
    assert bent.result.tcp.xyz_m[2] > zero.result.tcp.xyz_m[2] + 0.5
    assert (np.abs(pixels(zero._png).astype(int) - pixels(bent._png)).sum(axis=2) > 30).mean() \
        > 0.02


def test_a_rotated_tool_and_a_moved_base_change_the_picture_and_the_tcp(context):
    base, resolution = render(context, REQUEST, "3-reference", **FIXED)
    turned_spec = changed(REQUEST, 2, yaw=math.pi / 2)
    turned, turned_res = render(context, turned_spec, "4-tool-turned-90deg", **FIXED)
    moved_spec = changed(REQUEST, 0, x=0.5)
    moved, moved_res = render(context, moved_spec, "5-pedestal-moved-500mm", **FIXED)
    a, b, c = (pixels(x._png).astype(int) for x in (base, turned, moved))
    assert (np.abs(a - b).sum(axis=2) > 30).sum() > 100  # the fingers turned
    assert (np.abs(a - c).sum(axis=2) > 30).mean() > 0.05  # the whole robot moved
    assert len({base.result.model_revision, turned.result.model_revision,
                moved.result.model_revision}) == 3

    # The turn about the flange's z keeps the TCP on that axis and turns it by 90 degrees.
    assert fk.distance(turned.result.tcp.xyz_m, base.result.tcp.xyz_m) < 1e-5
    assert fk.angle_between(turned.result.tcp.quat_xyzw, base.result.tcp.quat_xyzw) == \
        pytest.approx(math.pi / 2, abs=1e-4)
    # The pedestal moved 0.5 m in x: so does the TCP, and nothing else.
    shift = np.subtract(moved.result.tcp.xyz_m, base.result.tcp.xyz_m)
    assert shift == pytest.approx([0.5, 0, 0], abs=1e-9)
    for answer, res in ((turned, turned_res), (moved, moved_res)):
        expected = tcp_of(res, answer.result.pose)
        assert fk.distance(answer.result.tcp.xyz_m, expected.xyz) < 1e-5
        assert fk.angle_between(answer.result.tcp.quat_xyzw, expected.quat) < 1e-4


def test_the_collision_overlay_and_the_text_only_answer(context):
    overlay, _ = render(context, REQUEST, "6-collision-overlay",
                        layers=["visual", "collision", "frames", "grid"])
    assert overlay.result.status == "complete" and overlay.result.triangles["collision"] > 1000
    text = server.call(context.__class__(load_catalog=context.load_catalog, renderer=None),
                       TOOLS["render_preview"], {"spec": REQUEST})
    assert text.result.status == "not_rendered" and text._png is None
    assert [d.code for d in text.diagnostics] == ["RUNTIME_RENDERER_UNAVAILABLE"]
    folder = os.environ.get("RDSA_PREVIEW_PICTURES")
    if folder:
        Path(folder, "7-text-only.json").write_text(json.dumps(
            text.model_dump(mode="json", by_alias=True), indent=2))


def test_over_a_real_stdio_client(installed):
    pytest.importorskip("mcp")
    import anyio
    from conftest import with_path
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    root = Path(__file__).resolve().parents[1]

    async def main():
        # Pictures leave the server only when the user releases them (#319).
        params = StdioServerParameters(command=sys.executable,
                                       args=["-m", "rdsa.mcp", "--release", "render=release"],
                                       cwd=str(root), env=with_path(root))
        async with Client(params) as client:
            resolved = await client.call_tool("resolve_assembly", {"spec": REQUEST})
            handle = resolved.structured_content["result"]["handle"]
            shown = await client.call_tool("render_preview", {
                "model": handle, "joints": {"wrist_2_joint": 90}, "angle_unit": "deg"})
            read = await client.read_resource(shown.structured_content["result"]["image"]["uri"])
            return shown, read

    shown, read = anyio.run(main)
    assert not shown.is_error, shown.structured_content["diagnostics"]
    result = shown.structured_content["result"]
    assert result["status"] == "complete"
    png = base64.b64decode(shown.content[1].data)
    assert base64.b64decode(read.contents[0].blob) == png
    assert hashlib.sha256(png).hexdigest() == result["image"]["sha256"]
    assert result["pose"]["wrist_2_joint"] == pytest.approx(math.pi / 2)
    assert len(json.dumps(shown.structured_content)) < 30_000
