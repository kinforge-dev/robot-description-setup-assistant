"""Collision proxies with measured geometry change (#268): derived only on request, reviewed,
applied to a new revision or discarded, and visible to the package verifier. Every expected
number is worked out by hand from mesh_fixtures."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from mesh_fixtures import boxes_stl, channel_stl, cube_stl  # noqa: E402
from rdsa.api import Client  # noqa: E402
from rdsa.authoring import proxies  # noqa: E402
from rdsa.contracts import definition as D  # noqa: E402
from rdsa.contracts.diagnostics import DiagnosticError  # noqa: E402
from rdsa.geometry import proxy as P  # noqa: E402
from rdsa.geometry.decode import decode  # noqa: E402
from rdsa.project.store import ProjectError, ProjectStore  # noqa: E402
from rdsa.workspace.roots import Workspace  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
ZERO = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}
TURNED = {"translation_m": [0.1, -0.05, 0.02], "rpy_rad": [0.3, -0.2, 1.1]}


def read(tmp_path: Path, data: bytes, name: str = "m.stl"):
    file = tmp_path / name
    file.write_bytes(data)
    return decode(file, name)


def identity():
    return np.eye(4)


# The geometry ----------------------------------------------------------------------------------


def test_the_hull_of_a_box_is_the_box(tmp_path):
    mesh = read(tmp_path, cube_stl(100.0))
    result = P.derive(mesh.points, mesh.triangles, unit_m=0.001, placement=identity(),
                      request=P.Request(method="convex_hull", tolerance_m=1e-4),
                      source_sha256="s")
    metrics = result.candidate.metrics
    assert not result.candidate.flagged
    assert metrics.deviation.hausdorff_m < 1e-12
    assert metrics.source_bounds_m == ((-0.05, -0.05, -0.05), (0.05, 0.05, 0.05))
    assert metrics.proxy_bounds_m == metrics.source_bounds_m
    assert metrics.proxy_triangles == 12 and metrics.open_edges == 0
    assert metrics.pairs > 0 and metrics.seconds >= 0
    assert result.candidate.proxy_sha256 == hashlib.sha256(result.stl).hexdigest()


def test_a_hull_that_fills_a_thin_walled_channel_is_flagged(tmp_path):
    mesh = read(tmp_path, channel_stl())
    result = P.derive(mesh.points, mesh.triangles, unit_m=0.001, placement=identity(),
                      request=P.Request(method="convex_hull", tolerance_m=0.001),
                      source_sha256="s", contacts={"inner_wall": (0.002, 0.02, 0.03)})
    candidate = result.candidate
    assert candidate.flagged
    codes = [reason.code for reason in candidate.reasons]
    assert codes[0] == "PROXY_TOLERANCE_EXCEEDED"
    # The top of the hull spans the 56 mm gap: its middle is 28 mm from either wall.
    deviation = candidate.metrics.deviation
    assert 0.0265 < deviation.proxy_to_source_m <= 0.028 + 1e-9
    # Inside the hull, the walls and floor are at most a wall (2 mm) from its faces.
    assert deviation.source_to_proxy_m <= 0.002 + 1e-9
    assert deviation.hausdorff_m == deviation.proxy_to_source_m
    assert "adds volume" in candidate.reasons[0].message
    # Near the inner wall the hull's face lies 2 mm away: the wall's thickness.
    contact = candidate.metrics.contacts[0]
    assert contact.frame == "inner_wall" and contact.samples > 0
    assert "PROXY_CONTACT_CHANGED" in codes


def test_vertex_clustering_loses_the_thin_floor_and_says_so(tmp_path):
    mesh = read(tmp_path, channel_stl())
    result = P.derive(mesh.points, mesh.triangles, unit_m=0.001, placement=identity(),
                      request=P.Request(method="vertex_clustering", tolerance_m=0.0005,
                                        cell_m=0.005), source_sha256="s")
    candidate = result.candidate
    assert candidate.flagged and candidate.metrics.proxy_triangles < 36
    assert {"PROXY_TOLERANCE_EXCEEDED", "PROXY_BOUNDS_CHANGED"} <= {
        r.code for r in candidate.reasons}
    with pytest.raises(DiagnosticError) as error:
        P.derive(mesh.points, mesh.triangles, unit_m=0.001, placement=identity(),
                 request=P.Request(method="vertex_clustering", tolerance_m=0.001),
                 source_sha256="s")
    assert error.value.diagnostics[0].code == "PROXY_SETTING_MISSING"


def test_a_scaled_turned_mesh_keeps_its_units_and_placement(tmp_path):
    from rdsa.contracts.spec import Transform
    from rdsa.geometry.transform import from_transform

    mesh = read(tmp_path, boxes_stl([((0, 0, 0), (40, 20, 10))]))
    placement = np.array(from_transform(Transform.model_validate(TURNED)))
    result = P.derive(mesh.points, mesh.triangles, unit_m=0.001, placement=placement,
                      request=P.Request(method="convex_hull", tolerance_m=1e-5),
                      source_sha256="s")
    metrics = result.candidate.metrics
    # By hand: the corners of the 40 x 20 x 10 mm box, in metres, moved by the origin.
    corners = np.array([[x, y, z] for x in (0, 0.04) for y in (0, 0.02) for z in (0, 0.01)])
    moved = corners @ placement[:3, :3].T + placement[:3, 3]
    assert np.allclose(metrics.source_bounds_m[0], moved.min(axis=0), atol=1e-9)
    assert np.allclose(metrics.proxy_bounds_m[1], moved.max(axis=0), atol=1e-9)
    assert metrics.bounds_change_m < 1e-9 and not result.candidate.flagged
    # The proxy is written in the file's own millimetres, as its source.
    proxy = read(tmp_path, result.stl, "proxy.stl")
    assert np.allclose(np.min(proxy.points, axis=0), [0, 0, 0])
    assert np.allclose(np.max(proxy.points, axis=0), [40, 20, 10])


def test_the_same_input_gives_the_same_bytes(tmp_path):
    mesh = read(tmp_path, channel_stl())
    request = P.Request(method="convex_hull", tolerance_m=0.001, samples=500)
    a = P.derive(mesh.points, mesh.triangles, unit_m=0.001, placement=identity(),
                 request=request, source_sha256="s")
    b = P.derive(mesh.points, mesh.triangles, unit_m=0.001, placement=identity(),
                 request=request, source_sha256="s")
    assert a.stl == b.stl
    assert a.candidate.metrics.deviation == b.candidate.metrics.deviation


@pytest.mark.parametrize("points", [
    [(0, 0, 0), (1, 0, 0), (2, 0, 0), (3, 0, 0), (4, 0, 0)],
    [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (2, 3, 0)],
    [(0, 0, 0)] * 5,
])
def test_a_flat_or_straight_mesh_has_no_hull(points):
    with pytest.raises(DiagnosticError) as error:
        P.convex_hull(points)
    assert error.value.diagnostics[0].code == "PROXY_DEGENERATE"


def test_a_random_cloud_hull_holds_every_point():
    rng = np.random.default_rng(3)
    points = rng.normal(size=(400, 3))
    vertices, faces = P.convex_hull(points)
    a, b, c = vertices[faces[:, 0]], vertices[faces[:, 1]], vertices[faces[:, 2]]
    normal = np.cross(b - a, c - a)
    normal /= np.linalg.norm(normal, axis=1)[:, None]
    assert (points @ normal.T - np.einsum("ij,ij->i", normal, a)).max() < 1e-9
    assert P.edge_counts(vertices, faces) == (0, 0)  # closed, every edge twice
    assert len(vertices) - len(faces) * 3 // 2 + len(faces) == 2  # Euler


def test_point_to_triangle_distances_in_every_region():
    triangle_points = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]])
    queries = np.array([[0.2, 0.2, 1.0], [-1, -1, 0], [2, 0, 0], [0, 2, 0], [0.5, -1, 0],
                        [-1, 0.5, 0], [1, 1, 0]])
    found, pairs = P.distances(queries, triangle_points, np.array([[0, 1, 2]]))
    assert pairs == 7
    assert found == pytest.approx([1.0, math.sqrt(2), 1.0, 1.0, 1.0, 1.0, math.sqrt(0.5)])


def test_an_open_mesh_is_measured_and_warned_about(tmp_path):
    mesh = read(tmp_path, cube_stl(10.0))
    open_triangles = mesh.triangles[:-1]
    result = P.derive(mesh.points, open_triangles, unit_m=1.0, placement=identity(),
                      request=P.Request(method="convex_hull", tolerance_m=0.01),
                      source_sha256="s")
    assert "PROXY_SOURCE_NOT_CLOSED" in {w.code for w in result.candidate.warnings}


# Proposals in a project ------------------------------------------------------------------------


def tool_definition(**geometry) -> dict:
    """A tool with an offset shell (visual) and a pad of another name (collision)."""
    return {
        "schema": "rdsa.robot-definition", "version": "1.0", "id": "tool", "kind": "tool",
        "root": "body", "links": [{"id": "body", "geometry": [
            {"id": "shell", "role": "visual", "shape": "mesh",
             "mesh": {"path": "meshes/shell.stl", "unit": "mm"}, "origin": TURNED},
            {"id": "pad", "role": "collision", "shape": "mesh",
             "mesh": {"path": "meshes/pad_collision.stl", "unit": "mm"},
             "origin": {"translation_m": [0, 0, 0.05], "rpy_rad": [0, 0, 0]}},
            *geometry.get("more", [])]}],
        "frames": [{"id": "mount", "role": "mount", "link": "body", "transform": ZERO},
                   {"id": "tcp", "role": "tcp", "link": "body", "transform": ZERO}]}


@pytest.fixture
def project(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    (inputs / "tool" / "meshes").mkdir(parents=True)
    (inputs / "tool" / "meshes" / "shell.stl").write_bytes(channel_stl())
    (inputs / "tool" / "meshes" / "pad_collision.stl").write_bytes(cube_stl(20.0))
    outputs.mkdir()
    store = ProjectStore(Workspace(inputs, outputs))
    definition, found = D.validate(tool_definition())
    assert definition is not None, found
    store.create("cell", "cell", components=[definition])
    return store, inputs


def test_proposing_writes_a_review_and_changes_nothing(project):
    store, inputs = project
    before = store.open("cell")
    request = P.Request(method="convex_hull", tolerance_m=0.001, samples=500)
    proposal = proxies.propose(store, "cell", "tool", "body", "shell", request, folder="tool")
    after = store.open("cell")
    assert after.revision == before.revision and after.head.digest == before.head.digest
    assert {p.name for p in proposal.folder.iterdir()} == {"proxy.stl", "overlay.glb",
                                                            "proposal.json"}
    assert proposal.record["mapping"] == {
        "asset": f"rdsa-derived/tool/body/shell-convex_hull-"
                 f"{proposal.candidate.proxy_sha256[:8]}.stl",
        "geometry": "shell_proxy", "role": "collision", "source_role": "visual",
        "source_becomes": "visual", "action": "add",
        "warning": "body already has collision geometry pad; both would collide"}
    again = proxies.propose(store, "cell", "tool", "body", "shell", request, folder="tool")
    assert again.id == proposal.id
    assert (again.folder / "proxy.stl").read_bytes() == (proposal.folder / "proxy.stl"
                                                         ).read_bytes()
    from rdsa.verify import gltf_scene
    document, _buffers, needed = gltf_scene.read(proposal.folder / "overlay.glb")
    assert needed == [] and {n["name"] for n in document["nodes"]} >= {"source", "proxy"}
    proxies.discard(store, "cell", proposal.id)
    assert not proposal.folder.exists()
    assert store.open("cell").head.digest == before.head.digest


def test_a_flagged_proxy_is_applied_only_knowingly_and_the_source_is_untouched(project):
    store, inputs = project
    source = (inputs / "tool" / "meshes" / "shell.stl").read_bytes()
    proposal = proxies.propose(store, "cell", "tool", "body", "shell",
                               P.Request(method="convex_hull", tolerance_m=0.001, samples=500),
                               folder="tool")
    assert proposal.candidate.flagged
    with pytest.raises(DiagnosticError) as error:
        proxies.apply(store, "cell", 1, proposal.id)
    assert error.value.diagnostics[0].code == "PROXY_TOLERANCE_EXCEEDED"
    with pytest.raises(ProjectError) as conflict:
        proxies.apply(store, "cell", 7, proposal.id, accept_exceeding=True)
    assert conflict.value.code == "PROJECT_REVISION_CONFLICT"
    assert store.open("cell").revision == 1
    saved = proxies.apply(store, "cell", 1, proposal.id, accept_exceeding=True)
    head = saved.revision
    assert head.number == 2
    tool = head.components["tool"]
    geometry = {g.id: g for g in tool.links[0].geometry}
    assert geometry["shell"].role == "visual" and geometry["shell"].mesh.path == \
        "meshes/shell.stl"
    assert geometry["shell_proxy"].role == "collision"
    assert geometry["shell_proxy"].origin == geometry["shell"].origin  # placement kept
    assert geometry["shell_proxy"].mesh.unit == "mm"
    assert geometry["pad"].mesh.path == "meshes/pad_collision.stl"  # other names kept
    trace = tool.provenance["links.body.geometry.shell_proxy"]
    assert trace.provenance == "derived"
    assert trace.source == f"meshes/shell.stl@sha256:{hashlib.sha256(source).hexdigest()}"
    assert "exceeded and accepted" in (trace.note or "")
    assert "no mass property" in (trace.note or "")
    asset = head.assets[proposal.record["mapping"]["asset"]]
    assert asset.sha256 == proposal.candidate.proxy_sha256 and asset.mode == "embedded"
    assert (inputs / "tool" / "meshes" / "shell.stl").read_bytes() == source
    assert store.blob("cell", asset.path).read_bytes() == (proposal.folder / "proxy.stl"
                                                           ).read_bytes()
    assert tool.links[0].inertial is None  # nothing derived from the proxy
    with pytest.raises(DiagnosticError) as stale:
        proxies.apply(store, "cell", 2, proposal.id, accept_exceeding=True)
    assert stale.value.diagnostics[0].code == "PROXY_STALE"


def test_a_collision_source_is_replaced_in_place(project):
    store, _inputs = project
    proposal = proxies.propose(store, "cell", "tool", "body", "pad",
                               P.Request(method="convex_hull", tolerance_m=1e-4, samples=200),
                               folder="tool")
    assert proposal.record["mapping"]["action"] == "replace"
    tool = proxies.apply(store, "cell", 1, proposal.id).revision.components["tool"]
    pad = next(g for g in tool.links[0].geometry if g.id == "pad")
    assert pad.mesh.path.startswith("rdsa-derived/tool/body/pad-convex_hull-")
    assert "links.body.geometry.pad" in tool.provenance
    shell = next(g for g in tool.links[0].geometry if g.id == "shell")
    assert shell.role == "visual" and shell.mesh.path == "meshes/shell.stl"


def test_a_changed_or_missing_file_is_refused(project):
    store, inputs = project
    proposal = proxies.propose(store, "cell", "tool", "body", "pad",
                               P.Request(method="convex_hull", tolerance_m=1e-4, samples=200),
                               folder="tool")
    (proposal.folder / "proxy.stl").write_bytes(b"other")
    with pytest.raises(DiagnosticError) as error:
        proxies.apply(store, "cell", 1, proposal.id)
    assert error.value.diagnostics[0].code == "PROXY_FILE_CHANGED"
    for bad in ("0123456789abcdef", "nope"):
        with pytest.raises(DiagnosticError) as unknown:
            proxies.read(store, "cell", bad)
        assert unknown.value.diagnostics[0].code == "PROXY_PROPOSAL_UNKNOWN"
    request = P.Request(method="convex_hull", tolerance_m=1e-4)
    for args, code in ((("tool", "nolink", "pad"), "PROXY_LINK_UNKNOWN"),
                       (("tool", "body", "nothing"), "PROXY_SOURCE_NOT_MESH"),
                       (("other", "body", "pad"), "DRAFT_COMPONENT_UNKNOWN")):
        with pytest.raises(DiagnosticError) as refused:
            proxies.propose(store, "cell", *args, request, folder="tool")
        assert refused.value.diagnostics[0].code == code
    with pytest.raises(DiagnosticError) as folder:
        proxies.propose(store, "cell", "tool", "body", "pad", request)
    assert folder.value.diagnostics[0].code == "PROXY_FOLDER_MISSING"


def test_a_mesh_without_a_unit_is_not_measured(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    (inputs / "meshes").mkdir(parents=True)
    outputs.mkdir()
    store = ProjectStore(Workspace(inputs, outputs))
    document = tool_definition()
    del document["links"][0]["geometry"][0]["mesh"]["unit"]
    definition, _found = D.validate(document)
    store.create("cell", "cell", components=[definition])
    with pytest.raises(DiagnosticError) as error:
        proxies.propose(store, "cell", "tool", "body", "shell",
                        P.Request(method="convex_hull", tolerance_m=1e-3), folder=".")
    assert error.value.diagnostics[0].code == "MESH_UNIT_MISSING"


# Through MCP, into a package and its verifier ---------------------------------------------------

ARM = {**json.loads(json.dumps(__import__("yaml").safe_load(
    (ROOT / "schemas/examples/robot-definition/two_link_arm.yaml").read_text())))}
ARM["links"][1]["geometry"][0]["mesh"]["unit"] = "mm"


@pytest.fixture
def mcp(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    (inputs / "arm" / "meshes").mkdir(parents=True)
    (inputs / "arm" / "meshes" / "base.stl").write_bytes(cube_stl(100.0, (0, 0, 50)))
    (inputs / "arm" / "meshes" / "link1.stl").write_bytes(
        boxes_stl([((0, -20, -20), (200, 20, 20))]))
    outputs.mkdir()
    c = Client([ROOT / "rdsa_parts" / "catalog.yaml"], inputs, outputs)
    assert c.call("create_draft", {"project": "cell", "id": "cell"}).status == "ok"
    created = c.call("edit_draft", {"project": "cell", "expected_revision": 1, "edits": [
        {"op": "create", "path": "two_link_arm", "value": ARM}]})
    assert created.status == "ok", created.diagnostics
    return c, outputs


def test_a_missing_collision_file_still_fails_and_no_proxy_is_made(mcp, tmp_path):
    c, outputs = mcp
    (tmp_path / "in" / "arm" / "meshes" / "link1.stl").unlink()
    final = c.call("finalize_draft", {"project": "cell", "component": "two_link_arm",
                                      "folder": "arm"})
    assert final.status != "ok"
    assert not (outputs / "cell" / "outputs" / "proxies").exists()


def test_mcp_proposes_applies_and_the_package_verifier_reports_the_derived_role(mcp):
    from rdsa.targets.portable import derived_check

    c, outputs = mcp
    proposed = c.call("propose_collision_proxy", {
        "project": "cell", "component": "two_link_arm", "link": "link1", "geometry": "body",
        "method": "convex_hull", "tolerance_m": 0.0005, "folder": "arm"})
    assert proposed.status == "ok", proposed.diagnostics
    assert proposed.result.flagged is False and proposed.result.metrics["pairs"] > 0
    assert proposed.result.files[1].endswith("/overlay.glb")
    applied = c.call("apply_collision_proxy", {"project": "cell",
                                               "proposal": proposed.result.proposal,
                                               "expected_revision": 2})
    assert applied.status == "ok", applied.diagnostics
    assert applied.result.revision == 3 and applied.result.geometry == "body_proxy"
    final = c.call("finalize_draft", {"project": "cell", "component": "two_link_arm",
                                      "folder": "arm"})
    assert final.status == "ok", final.diagnostics
    resolved = c.call("resolve_assembly", {"spec": {"id": "cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": final.result.handle},
         "transform": ZERO}]}})
    assert resolved.status == "ok", resolved.diagnostics
    exported = c.call("export_model", {"model": resolved.result.handle,
                                       "target": "ros2_description"})
    assert exported.status == "ok", exported.diagnostics
    package = outputs / exported.result.path / exported.result.entry
    derived = json.loads((package / "provenance.json").read_text())["components"][
        "two_link_arm"]["derived"]
    assert derived[0]["role"] == "collision" and derived[0]["geometry"] == "body_proxy"
    check = derived_check(package)
    assert check.status == "pass" and not check.required
    assert "derived from meshes/link1.stl@sha256:" in check.summary
    urdf = (package / "urdf" / "two_link_arm.xacro").read_text()
    assert "rdsa-derived/two_link_arm/link1/body-convex_hull-" in urdf
    (package / derived[0]["path"]).write_bytes(b"changed")
    broken = derived_check(package)
    assert broken.status == "fail"
    assert broken.diagnostics[0].code == "DERIVED_GEOMETRY_CHANGED"
    discarded = c.call("discard_collision_proxy", {"project": "cell",
                                                   "proposal": proposed.result.proposal})
    assert discarded.status == "ok"
