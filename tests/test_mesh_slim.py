"""mesh_slim / optimize_meshes: duplicates go, shape and materials stay."""
import gzip
import subprocess
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("meshoptimizer")
trimesh = pytest.importorskip("trimesh")
pytest.importorskip("collada")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import mesh_slim  # noqa: E402
import optimize_meshes  # noqa: E402

HEAD = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">\n'
    '<asset><unit name="meter" meter="1"/><up_axis>Y_UP</up_axis></asset>\n'
)
COLORS = ["0.8 0.1 0.1 1", "0.1 0.1 0.8 1"]


def _soup(mesh):
    """Unwelded triangles, each followed by its flipped copy."""
    tri = mesh.triangles
    return np.stack([tri, tri[:, ::-1]], axis=1).reshape(-1, 3)


def vendor_dae(meshes, per_geometry: bool) -> str:
    """The two layouts the vendor packages use, one material per mesh."""
    effects = "".join(
        f'<effect id="mat{i}-fx"><profile_COMMON><technique sid="t"><lambert><diffuse>'
        f"<color>{c}</color></diffuse></lambert></technique></profile_COMMON></effect>"
        for i, c in enumerate(COLORS)
    )
    materials = "".join(
        f'<material id="mat{i}" name="mat{i}"><instance_effect url="#mat{i}-fx"/></material>'
        for i in range(2)
    )

    def geometry(name, parts):
        pos = np.concatenate([p for _, p in parts])
        nums = " ".join(f"{v:.6g}" for v in pos.reshape(-1))
        norm = " ".join(["0 0 1"] * len(pos))
        params = "".join(f'<param name="{a}" type="float"/>' for a in "XYZ")
        out = f'<geometry id="{name}" name="{name}"><mesh>'
        for key, data in (("pos", nums), ("norm", norm)):
            out += (
                f'<source id="{name}-{key}"><float_array id="{name}-{key}-a" '
                f'count="{pos.size}">{data}</float_array><technique_common><accessor '
                f'source="#{name}-{key}-a" count="{len(pos)}" stride="3">{params}'
                "</accessor></technique_common></source>"
            )
        out += (
            f'<vertices id="{name}-v"><input semantic="POSITION" source="#{name}-pos"/>'
            "</vertices>"
        )
        start = 0
        for i, p in parts:
            idx = " ".join(f"{k} {k}" for k in range(start, start + len(p)))
            start += len(p)
            out += (
                f'<triangles count="{len(p) // 3}" material="mat{i}">'
                f'<input semantic="VERTEX" source="#{name}-v" offset="0"/>'
                f'<input semantic="NORMAL" source="#{name}-norm" offset="1"/>'
                f"<p>{idx}</p></triangles>"
            )
        return out + "</mesh></geometry>"

    parts = [(i, _soup(m)) for i, m in enumerate(meshes)]
    names = {f"geo{i}": [p] for i, p in enumerate(parts)} if per_geometry else {"geo": parts}
    nodes = "".join(
        f'<node id="n-{n}"><instance_geometry url="#{n}"><bind_material><technique_common>'
        + "".join(f'<instance_material symbol="mat{i}" target="#mat{i}"/>' for i, _ in ps)
        + "</technique_common></bind_material></instance_geometry></node>"
        for n, ps in names.items()
    )
    return (
        HEAD
        + f"<library_effects>{effects}</library_effects>"
        + f"<library_materials>{materials}</library_materials><library_geometries>"
        + "".join(geometry(n, ps) for n, ps in names.items())
        + '</library_geometries><library_visual_scenes><visual_scene id="s" name="s">'
        + nodes
        + '</visual_scene></library_visual_scenes><scene><instance_visual_scene url="#s"/>'
        "</scene></COLLADA>"
    )


@pytest.fixture
def parts():
    ball = trimesh.creation.icosphere(subdivisions=5, radius=100)
    box = trimesh.creation.box(extents=(50, 60, 70))
    box.apply_translation((0, 0, 200))
    return [ball, box]


@pytest.fixture(params=[False, True], ids=["one-geometry", "geometry-per-material"])
def dae(request, parts, tmp_path):
    path = tmp_path / "visual" / "link.dae"
    path.parent.mkdir()
    path.write_text(vendor_dae(parts, request.param))
    return path


def _colors(scene):
    return sorted(
        tuple(np.asarray(g.visual.material.to_pbr().baseColorFactor
                         if hasattr(g.visual.material, "to_pbr")
                         else g.visual.material.baseColorFactor)[:3].tolist())
        for g in scene.geometry.values()
    )


def test_slim_dae_reduces_triangles_and_keeps_shape_and_colors(dae, parts):
    before = trimesh.load(dae, force="scene")
    _, status, n_before, n_after, *_ = mesh_slim.slim_file([dae], 0.002)
    after = trimesh.load(dae, force="scene")

    assert status == "ok"
    assert n_before == 2 * sum(len(p.faces) for p in parts)
    assert n_after < n_before / 5
    limit = 0.004 * np.linalg.norm(before.extents)
    assert np.abs(before.bounds - after.bounds).max() < limit
    assert _colors(before) == _colors(after)
    sphere = max(after.geometry.values(), key=lambda g: len(g.faces))
    assert np.abs(np.linalg.norm(sphere.vertices, axis=1) - 100).max() < limit


def test_slim_dae_keeps_both_windings_for_rviz(dae):
    mesh_slim.slim_file([dae], 0.002)
    vertices, groups = mesh_slim.read_dae(dae.read_text())
    for _, _, f in groups:
        rolled = {tuple(np.roll(t, -int(np.argmin(t)))) for t in f.tolist()}
        flipped = {tuple(np.roll(t[::-1], -int(np.argmin(t[::-1])))) for t in f.tolist()}
        assert rolled == flipped
        assert len(mesh_slim.dedupe_faces(f)) == len(f) // 2


def test_second_run_changes_nothing(dae):
    mesh_slim.slim_file([dae], 0.002)
    first = dae.read_bytes()
    assert mesh_slim.slim_file([dae], 0.002)[1] == "already slim"
    assert dae.read_bytes() == first


def test_gzipped_input_stays_gzipped_and_reproducible(dae):
    plain = dae.read_bytes()
    results = []
    for _ in range(2):
        dae.write_bytes(gzip.compress(plain))
        mesh_slim.slim_file([dae], 0.002)
        results.append(dae.read_bytes())
    assert results[0] == results[1]
    # Byte-identical to the filter's clean command, or git sees a modified file.
    slim = gzip.decompress(results[0])
    clean = subprocess.run(["gzip", "-n", "-9"], input=slim, stdout=subprocess.PIPE, check=False)
    assert results[0] == clean.stdout


def test_unknown_layout_is_left_alone(tmp_path):
    f = tmp_path / "x.dae"
    f.write_text(HEAD + "<library_geometries/></COLLADA>")
    before = f.read_bytes()
    assert "unexpected" in mesh_slim.slim_file([f], 0.002)[1]
    assert f.read_bytes() == before


def test_slim_stl(tmp_path, parts):
    f = tmp_path / "x.stl"
    f.write_bytes(parts[0].export(file_type="stl"))
    _, status, before, after, *_ = mesh_slim.slim_file([f], 0.002)
    assert status == "ok" and after < before / 5
    m = trimesh.load(f)
    assert len(m.faces) == after
    assert m.is_watertight and m.volume > 0


def test_collision_meshes_are_not_selected(tmp_path):
    for kind in ("visual", "collision"):
        (tmp_path / "meshes" / "r" / kind).mkdir(parents=True)
        (tmp_path / "meshes" / "r" / kind / "a.stl").touch()
    assert [p.parent.name for p in mesh_slim.find_visuals(tmp_path)] == ["visual"]


@pytest.mark.parametrize("slim_first", [False, True])
def test_glb_is_single_copy_and_double_sided(dae, tmp_path, slim_first):
    if slim_first:
        mesh_slim.slim_file([dae], 0.002)
    source = trimesh.load(dae, force="scene")
    out = tmp_path / "out.glb"
    ok, msg = optimize_meshes.convert_one(dae, out, use_draco=False, error=0.002)
    assert ok, msg
    glb = trimesh.load(out, force="scene")
    assert all(g.visual.material.doubleSided for g in glb.geometry.values())
    assert _colors(glb) == _colors(source)
    assert np.abs(glb.bounds - source.bounds).max() < 0.004 * np.linalg.norm(source.extents)
    n_source = sum(len(g.faces) for g in source.geometry.values())
    n_glb = sum(len(g.faces) for g in glb.geometry.values())
    # A slimmed source only loses its flipped copies; a raw one is simplified too.
    assert n_glb == n_source // 2 if slim_first else n_glb < n_source / 5


def test_letters_of_a_logo_keep_their_shape():
    """Flat strips that are thinner than the error, in a zigzag like the letter W."""
    x = np.linspace(0, 10, 41)
    y = np.abs((x % 5) - 2.5) * 2
    vertices = np.concatenate([np.stack([x, y + d, 0 * x], axis=1) for d in (0, 0.5)])
    k = np.arange(40)
    faces = np.concatenate([np.stack([k, k + 1, k + 41], axis=1),
                            np.stack([k + 1, k + 42, k + 41], axis=1)])
    limit = 1.0
    assert mesh_slim.surface(vertices, mesh_slim._simplify(vertices, faces, limit)) < 0.9 * (
        mesh_slim.surface(vertices, faces))
    slim = mesh_slim.simplify(vertices, faces, limit)
    assert len(slim) < len(faces)
    assert mesh_slim.surface(vertices, slim) >= 0.95 * mesh_slim.surface(vertices, faces)
