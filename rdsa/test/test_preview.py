"""render_preview (#244) without ROS: the stand-in URDF of test_resolve, with mesh files made here.

What is checked: the reported TCP agrees with the kinematics of the URDF text at the drawn pose,
a turned joint and the collision layer change the pixels, a missing collision mesh makes a
partial picture, a server without a renderer answers in text and keeps the handle, and a cached
picture is never served for another revision, session or workspace.
"""
from __future__ import annotations

import hashlib
import json
import math
import struct
import zlib
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from rdsa.contracts.diagnostics import DiagnosticError  # noqa: E402
from rdsa.export import kinematics as fk  # noqa: E402
from rdsa.mcp import server  # noqa: E402
from rdsa.mcp.tools import TOOLS, Context, read_preview  # noqa: E402
from rdsa.preview import meshes  # noqa: E402
from rdsa.resolve import model_revision  # noqa: E402
from rdsa.service import Service  # noqa: E402
from rdsa.workspace.handles import HandleRegistry  # noqa: E402
from test_resolve import EXPANDED  # noqa: E402
from test_service import fake_expand  # noqa: E402
from test_spec import REQUEST  # noqa: E402

VISUAL = "package://ur_description/meshes/ur10e/visual/base.dae"
COLLISION = "package://ur_description/meshes/ur10e/collision/base.stl"


def stl_box(half: tuple[float, float, float], centre=(0.0, 0.0, 0.0)) -> bytes:
    from rdsa.preview import _box

    lo = np.asarray(centre) - half
    tris = _box(lo, np.asarray(centre) + half).astype("<f4")
    body = b"".join(struct.pack("<3f", 0, 0, 0) + t.tobytes() + b"\0\0" for t in tris)
    return b"\0" * 80 + struct.pack("<I", len(tris)) + body


# A box 0.2 x 0.1 x 0.3 m written in mm, Y up, through a node matrix: three conversions at once.
DAE = """<?xml version="1.0"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
  <asset><unit name="millimeter" meter="0.001"/><up_axis>Y_UP</up_axis></asset>
  <library_effects><effect id="e"><profile_COMMON><technique sid="t"><phong>
    <diffuse><color>0.2 0.4 0.9 1</color></diffuse></phong></technique></profile_COMMON>
  </effect></library_effects>
  <library_materials><material id="m"><instance_effect url="#e"/></material></library_materials>
  <library_geometries><geometry id="g"><mesh>
    <source id="p"><float_array id="pa" count="24">{points}</float_array>
      <technique_common><accessor source="#pa" count="8" stride="3"/></technique_common></source>
    <vertices id="v"><input semantic="POSITION" source="#p"/></vertices>
    <polylist material="s" count="6"><input semantic="VERTEX" source="#v" offset="0"/>
      <vcount>4 4 4 4 4 4</vcount><p>0 3 2 1 4 5 6 7 0 1 5 4 1 2 6 5 2 3 7 6 3 0 4 7</p>
    </polylist></mesh></geometry></library_geometries>
  <library_visual_scenes><visual_scene id="s"><node>
    <matrix>2 0 0 0 0 2 0 0 0 0 2 0 0 0 0 1</matrix>
    <instance_geometry url="#g"><bind_material><technique_common>
      <instance_material symbol="s" target="#m"/></technique_common></bind_material>
    </instance_geometry></node></visual_scene></library_visual_scenes>
  <scene><instance_visual_scene url="#s"/></scene>
</COLLADA>
"""
# x 100, y (up) 150, z 50 mm before the matrix doubles them: 0.2 x 0.1 x 0.3 m in Z up
CORNERS = [(x, y, z) for y in (-75, 75) for x, z in ((-50, -25), (50, -25), (50, 25), (-50, 25))]


@pytest.fixture
def files(tmp_path) -> dict[str, Path]:
    visual = tmp_path / "base.dae"
    visual.write_text(DAE.format(points=" ".join(f"{v:g}" for c in CORNERS for v in c)))
    collision = tmp_path / "base.stl"
    collision.write_bytes(stl_box((0.12, 0.07, 0.17)))
    return {VISUAL: visual, COLLISION: collision}


def digests_of(files: dict[str, Path]) -> dict[str, str | None]:
    return {uri: hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
            for uri, path in files.items()}


def make_context(files: dict[str, Path], **extra) -> Context:
    def digests(_urdf):
        return digests_of(files)

    def revision(urdf):
        return model_revision(urdf, digests_of(files))

    service = Service(_catalog(), expand=fake_expand, revision=revision, digests=digests,
                      installed=lambda _p: None)
    context = Context(load_catalog=_catalog, handles=HandleRegistry(ttl_s=600),
                      locate=lambda uri: files.get(uri) if files.get(uri, Path("/-")).exists()
                      else None, **extra)
    context._service = service
    return context


def _catalog():
    from rdsa.catalog import Catalog, read_file

    root = Path(__file__).resolve().parents[2]
    return Catalog(*read_file(root / "rdsa_parts" / "catalog.yaml", "rdsa_parts"))


def call(context: Context, name: str, **arguments):
    return server.call(context, TOOLS[name], arguments)


def handle_of(context: Context) -> str:
    answer = call(context, "resolve_assembly", spec=REQUEST)
    assert answer.status == "ok", answer.diagnostics
    return answer.result.handle


def pixels(png: bytes):
    """Decode the PNGs this renderer writes (8-bit RGB, filter 0), as an array."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", png[16:24])
    at, data = 8, b""
    while at < len(png):
        size = struct.unpack(">I", png[at:at + 4])[0]
        kind = png[at + 4:at + 8]
        if kind == b"IDAT":
            data += png[at + 8:at + 8 + size]
        at += 12 + size
    raw = np.frombuffer(zlib.decompress(data), dtype=np.uint8).reshape(height, 1 + width * 3)
    assert not raw[:, 0].any()
    return raw[:, 1:].reshape(height, width, 3)


# Mesh files ---------------------------------------------------------------------------------

def test_collada_units_up_axis_node_matrix_and_colour(files):
    tris, colours = meshes.read(files[VISUAL].read_bytes(), "base.dae")
    assert tris.shape == (12, 3, 3)
    size = tris.reshape(-1, 3).max(axis=0) - tris.reshape(-1, 3).min(axis=0)
    assert size == pytest.approx([0.2, 0.1, 0.3])  # x, then y and z of Y up turned to Z up
    assert colours[0] == pytest.approx([0.2, 0.4, 0.9])


def test_stl_binary_and_ascii_and_obj():
    binary, _ = meshes.read(stl_box((1, 2, 3)), "a.STL")
    assert binary.shape == (12, 3, 3) and binary.max() == pytest.approx(3)
    ascii_stl = b"solid s\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\n" \
                b"vertex 0 1 0\nendloop\nendfacet\nendsolid s\n"
    assert meshes.read(ascii_stl, "a.stl")[0].tolist() == [[[0, 0, 0], [1, 0, 0], [0, 1, 0]]]
    obj = b"v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf 1/1 2/2 3/3 4/4\n"
    assert meshes.read(obj, "q.obj")[0].shape == (2, 3, 3)
    with pytest.raises(meshes.MeshError):
        meshes.read(b"\x00garbage", "x.stl")
    with pytest.raises(meshes.MeshError):
        meshes.read(b"", "x.glb")


# Pictures and numbers ------------------------------------------------------------------------

def test_neutral_preview_is_complete_and_names_its_model(files):
    context = make_context(files)
    handle = handle_of(context)
    answer = call(context, "render_preview", model=handle)
    assert answer.status == "ok", answer.diagnostics
    out = answer.result
    model = context.resolution(handle).model
    assert out.status == "complete" and not out.missing and not answer.diagnostics
    assert out.model_handle == handle
    assert out.model_revision == model.identity.model_revision is not None
    assert out.urdf_sha256 == model.identity.urdf_sha256
    assert out.image.uri.startswith("rdsa://preview/preview_")
    assert out.image.sha256 == hashlib.sha256(answer._png).hexdigest()
    image = pixels(answer._png)
    assert image.shape == (480, 640, 3)
    assert out.pose["shoulder_pan_joint"] == 0.0 and "shoulder_pan_joint" in out.neutral
    # the right knuckle follows the left as its mimic, and its 0 is inside its limits
    assert out.pose["robotiq_85_right_knuckle_joint"] == 0.0
    assert out.triangles == {"visual": 12 + 4 * 24, "collision": 0}  # dae box + pedestal
    assert out.layers == ["visual", "frames", "grid"]
    assert out.camera["projection"] == "perspective" and out.camera["fov_deg"] == 30
    assert out.tcp.name == "gripper.tcp"
    assert "complete picture" in out.description and "gripper.tcp" in out.description
    # the drawn image is not blank: the model's colour is in it
    assert (np.abs(image.astype(int) - [247, 247, 250]).sum(axis=2) > 60).mean() > 0.02


def tcp_from_urdf(values: dict[str, float]) -> fk.Pose:
    return fk.link_pose(EXPANDED, "robotiq_2f85_tcp", values)


@pytest.mark.parametrize("degrees", [0, 90])
def test_reported_tcp_agrees_with_the_urdf_at_the_pose(files, degrees):
    context = make_context(files)
    handle = handle_of(context)
    answer = call(context, "render_preview", model=handle, angle_unit="deg",
                  joints={"shoulder_pan_joint": degrees})
    out = answer.result
    assert out.pose["shoulder_pan_joint"] == pytest.approx(math.radians(degrees), abs=1e-15)
    expected = tcp_from_urdf({"shoulder_pan_joint": math.radians(degrees)})
    # The URDF text has yaw 1.5708 where the model keeps pi / 2: ~5 um at 0.2 m, so 1e-5.
    assert fk.distance(out.tcp.xyz_m, expected.xyz) < 1e-5
    assert fk.angle_between(out.tcp.quat_xyzw, expected.quat) < 1e-4
    # and exactly the model's own frame at zero
    if degrees == 0:
        frame = context.resolution(handle).model.frame("gripper.tcp")
        assert out.tcp.xyz_m == pytest.approx(frame.pose_at_zero[:3], abs=1e-12)


def test_a_turned_joint_and_the_collision_layer_change_the_pixels(files):
    context = make_context(files)
    handle = handle_of(context)
    fixed = {"azimuth_deg": 30, "elevation_deg": 30, "target_m": (0, 0, 0.6),
             "distance_m": 3.0, "layers": ["visual", "frames"]}
    zero = call(context, "render_preview", model=handle, **fixed)
    turned = call(context, "render_preview", model=handle, joints={"shoulder_pan_joint": 1.2},
                  **fixed)
    both = call(context, "render_preview", model=handle,
                **{**fixed, "layers": ["visual", "collision", "frames"]})
    a, b, c = (pixels(x._png).astype(int) for x in (zero, turned, both))
    assert (np.abs(a - b).sum(axis=2) > 30).sum() > 200
    assert (np.abs(a - c).sum(axis=2) > 30).sum() > 200
    assert both.result.triangles["collision"] == 12 + 4 * 24
    # the collision overlay is orange where it is: more red than blue
    changed = np.abs(a - c).sum(axis=2) > 30
    assert (c[changed][:, 0] > c[changed][:, 2]).mean() > 0.8
    # The TCP is the same at both pictures of zero, and moved by the turn.
    assert zero.result.tcp == both.result.tcp != turned.result.tcp


def test_a_missing_collision_mesh_is_a_partial_picture(files):
    files[COLLISION].unlink()
    context = make_context(files)
    # No handle can be made (resolve_assembly says the model is incomplete) ...
    assert call(context, "resolve_assembly", spec=REQUEST).result.handle is None
    # ... but the spec can be drawn as it is, with the gap marked.
    answer = call(context, "render_preview", spec=REQUEST,
                  layers=["visual", "collision", "frames"])
    out = answer.result
    assert answer.status == "ok" and out.status == "partial" and out.model_handle is None
    assert [(m.link, m.role, m.uri) for m in out.missing] == [
        ("base_link_inertia", "collision", COLLISION)]
    codes = [d.code for d in answer.diagnostics]
    assert "MESH_MISSING" in codes
    assert any(d.code == "MESH_MISSING" and d.severity == "warning" and "collision" in d.role
               for d in answer.diagnostics)
    image = pixels(answer._png)
    assert tuple(image[1, 320]) == (217, 0, 191)  # the magenta border
    assert "PARTIAL" in out.description
    # Only the visual layer: nothing is missing, so the picture is complete.
    visual = call(context, "render_preview", spec=REQUEST, layers=["visual"]).result
    assert visual.status == "complete"


def test_a_changed_mesh_is_never_drawn_as_the_old_model(files):
    context = make_context(files)
    model = context.service().resolution(REQUEST)
    files[VISUAL].write_text(files[VISUAL].read_text().replace("0.2 0.4 0.9", "0.9 0.1 0.1"))
    from rdsa.service.preview import PreviewInput, Previews, preview

    held, _ = preview(model, PreviewInput(spec=REQUEST), handle=None, workspace="w",
                      session="s", cache=Previews(), issue=lambda _h: "t",
                      locate=lambda uri: files[uri])
    assert held.out.status == "partial"
    assert held.out.missing[0].reason == "changed since the model was resolved"


def test_without_a_renderer_the_answer_is_text_and_the_handle_stays(files):
    context = make_context(files, renderer=None)
    handle = handle_of(context)
    answer = call(context, "render_preview", model=handle, joints={"shoulder_pan_joint": 0.5})
    out = answer.result
    assert answer.status == "ok" and out.status == "not_rendered" and out.image is None
    assert answer._png is None
    assert [d.code for d in answer.diagnostics] == ["RUNTIME_RENDERER_UNAVAILABLE"]
    assert answer.diagnostics[0].category == "environment"
    assert out.model_handle == handle and out.tcp is not None
    expected = tcp_from_urdf({"shoulder_pan_joint": 0.5})
    assert fk.distance(out.tcp.xyz_m, expected.xyz) < 1e-5
    assert "no picture" in out.description
    assert context.resolution(handle).model.identity.model_revision == out.model_revision


def test_text_only_on_request_says_nothing_is_wrong(files):
    context = make_context(files)
    answer = call(context, "render_preview", model=handle_of(context), image=False)
    assert answer.result.status == "not_rendered" and not answer.diagnostics


def test_bad_joints_and_frames_are_refused(files):
    context = make_context(files)
    handle = handle_of(context)
    cases = {
        "ARGUMENT_JOINT_UNKNOWN": {"joints": {"elbow": 1}},
        "ARGUMENT_JOINT_MIMIC": {"joints": {"robotiq_85_right_knuckle_joint": -0.1}},
        "ARGUMENT_JOINT_OUT_OF_LIMITS": {"joints": {"robotiq_85_left_knuckle_joint": 1.0}},
        "FRAME_UNKNOWN": {"tcp": "gripper.wrist_cam"},
        "ARGUMENT_INVALID": {"spec": REQUEST},  # and a handle: give one of them
    }
    for code, extra in cases.items():
        answer = call(context, "render_preview", model=handle, **extra)
        assert answer.status == "blocked", code
        assert answer.diagnostics[0].code == code
    assert call(context, "render_preview", model=handle, width=4000).status == "error"


# The cache and the preview resource ---------------------------------------------------------

def test_the_cache_is_bound_to_revision_session_and_workspace(files):
    context = make_context(files)
    handle = handle_of(context)
    first = call(context, "render_preview", model=handle)
    again = call(context, "render_preview", model=handle)
    assert not first.result.cached and again.result.cached
    assert again._png == first._png and again.result.image.uri != first.result.image.uri
    assert read_preview(context, first.result.image.uri) == first._png

    # Another session or workspace cannot read it, and does not hit its cache entry.
    other = make_context(files)
    other.previews = context.previews  # even with the same cache
    with pytest.raises(DiagnosticError) as refused:
        read_preview(other, first.result.image.uri)
    assert refused.value.diagnostics[0].code == "HANDLE_UNKNOWN"
    other.handles = context.handles
    with pytest.raises(DiagnosticError) as refused:
        read_preview(other, first.result.image.uri)
    assert refused.value.diagnostics[0].code == "HANDLE_FOREIGN"
    elsewhere = call(other, "render_preview", model=handle_of(other))
    assert not elsewhere.result.cached

    # A mesh changes: the old picture is refused, and the handle is stale.
    files[VISUAL].write_text(files[VISUAL].read_text().replace("0.2 0.4 0.9", "0.9 0.1 0.1"))
    with pytest.raises(DiagnosticError) as refused:
        read_preview(context, first.result.image.uri)
    assert refused.value.diagnostics[0].code == "HANDLE_STALE"
    stale = call(context, "render_preview", model=handle)
    # the read above found it stale and dropped it, as every use of a stale handle does
    assert stale.status == "blocked" and stale.diagnostics[0].code == "HANDLE_UNKNOWN"

    # Resolved again: a new revision, drawn anew, never the cached picture.
    renewed = call(context, "render_preview", model=handle_of(context))
    assert renewed.result.model_revision != first.result.model_revision
    assert not renewed.result.cached and renewed._png != first._png


def test_cache_key_covers_every_input_that_changes_pixels(files):
    from rdsa.service.preview import PreviewInput, cache_key

    context = make_context(files)
    resolution = context.service().resolution(REQUEST)
    scope = {"session": "s", "workspace": "w"}
    base = PreviewInput(model="m")
    key = cache_key(scope, resolution, base, {"j": 0.0}, "gripper.tcp")
    variants = [
        cache_key({"session": "s", "workspace": "x"}, resolution, base, {"j": 0.0}, "gripper.tcp"),
        cache_key(scope, resolution, base, {"j": 0.1}, "gripper.tcp"),
        cache_key(scope, resolution, base, {"j": 0.0}, "arm.tcp"),
        cache_key(scope, resolution, base.model_copy(update={"layers": ["visual"]}), {"j": 0.0},
                  "gripper.tcp"),
        cache_key(scope, resolution, base.model_copy(update={"view": "top"}), {"j": 0.0},
                  "gripper.tcp"),
        cache_key(scope, resolution, base.model_copy(update={"width": 320}), {"j": 0.0},
                  "gripper.tcp"),
    ]
    assert len({key, *variants}) == len(variants) + 1
    # the handle itself is not part of it: two handles of one revision share the picture
    assert cache_key(scope, resolution, PreviewInput(model="n"), {"j": 0.0}, "gripper.tcp") == key


def test_over_mcp_the_image_is_content_and_a_resource(files):
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from mcp.shared.exceptions import MCPError
    from rdsa.privacy import DisclosurePolicy

    context = make_context(files)
    context.privacy = DisclosurePolicy.configured(release=["render=release"])  # (#319)

    async def main():
        async with Client(server.build(context)) as client:
            names = [t.name for t in (await client.list_tools()).tools]
            assert "render_preview" in names
            templates = (await client.list_resource_templates()).resource_templates
            assert templates[0].uri_template == "rdsa://preview/{id}"
            resolved = await client.call_tool("resolve_assembly", {"spec": REQUEST})
            handle = resolved.structured_content["result"]["handle"]
            shown = await client.call_tool("render_preview", {"model": handle})
            assert not shown.is_error
            kinds = [c.type for c in shown.content]
            assert kinds == ["text", "image"]
            assert shown.content[1].mime_type == "image/png"
            import base64

            png = base64.b64decode(shown.content[1].data)
            result = shown.structured_content["result"]
            assert hashlib.sha256(png).hexdigest() == result["image"]["sha256"]
            text = json.dumps(result)
            # No image bytes in the structured result: neither the data nor the
            # base64 PNG signature (the random token may contain "png"; #410).
            assert shown.content[1].data not in text
            assert "ivborw0kggo" not in text.lower()
            read = await client.read_resource(result["image"]["uri"])
            assert base64.b64decode(read.contents[0].blob) == png
            with pytest.raises(MCPError):
                await client.read_resource("rdsa://preview/preview_nonsense")
    anyio.run(main)


def test_by_default_the_picture_stays_on_this_computer(files):
    """render is withheld unless the user releases it (#319): the reply keeps the digest and
    the description, but carries no image, and the resource is refused."""
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from mcp.shared.exceptions import MCPError

    context = make_context(files)

    async def main():
        async with Client(server.build(context)) as client:
            resolved = await client.call_tool("resolve_assembly", {"spec": REQUEST})
            handle = resolved.structured_content["result"]["handle"]
            shown = await client.call_tool("render_preview", {"model": handle})
            assert not shown.is_error
            assert [c.type for c in shown.content] == ["text"]
            image = shown.structured_content["result"]["image"]
            assert len(image["sha256"]) == 64
            with pytest.raises(MCPError, match="OPERATION_RENDER_WITHHELD"):
                await client.read_resource(image["uri"])
    anyio.run(main)


def test_without_numpy_the_reason_says_what_to_install(files, monkeypatch):
    import rdsa.preview

    real = rdsa.preview.importlib.util.find_spec
    monkeypatch.setattr(rdsa.preview.importlib.util, "find_spec",
                        lambda name: None if name == "numpy" else real(name))
    context = make_context(files)
    answer = call(context, "render_preview", model=handle_of(context))
    assert answer.result.status == "not_rendered" and answer.result.tcp is not None
    assert "numpy is not installed" in answer.diagnostics[0].message
    assert "Install numpy" in answer.diagnostics[0].next_action
