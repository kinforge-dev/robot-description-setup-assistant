#!/usr/bin/env python3
"""Deduplicate and simplify robot visual meshes, in place.

The vendor description packages carry CAD-density visuals: duplicated vertices,
every face stored twice (front + flipped copy, so RViz does not cull it), and
far more triangles than a robot viewer can show. For each visual mesh this:

  1. welds vertices that share a position,
  2. drops degenerate triangles and repeats (including the flipped copies),
  3. simplifies with meshoptimizer, bounded by a geometric error relative to
     the size of the mesh (default 0.1 % of its bounding-box diagonal), or less
     where that would eat a thin flat part such as a logo,
  4. computes normals that stay sharp at edges above 30 degrees.

COLLADA output re-adds one flipped copy of each remaining face: RViz ignores
the <double_sided> flag and would otherwise show see-through links. The copy
reuses the same positions. STL files stay as sided as they were. File names,
units and materials are unchanged, so no URDF needs editing. Collision meshes
are never touched.

Files may be plain or gzip-compressed (the "daegz" git filter stores them
compressed); each is written back the way it was found.

  python3 mesh_slim.py <description package dir> [--error 0.001] [--jobs 2]

Requires: numpy, meshoptimizer, and the gzip command for compressed files.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import re
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

DEFAULT_ERROR = 0.001
CREASE_DEG = 30.0
KEEP_AREA = 0.95
MARKER = "rdsa-mesh-slim"  # written to <authoring_tool>; marks finished files
GZIP_MAGIC = b"\x1f\x8b"


# --- geometry ---------------------------------------------------------------
def weld(vertices: np.ndarray, faces: np.ndarray, digits: int = 6):
    """Merge vertices at the same position (relative tolerance 10^-digits)."""
    if not len(vertices):
        return vertices, faces
    extent = float(np.ptp(vertices, axis=0).max()) or 1.0
    keys = np.round((vertices - vertices.min(axis=0)) / extent * 10**digits)
    _, first, inverse = np.unique(
        keys.astype(np.int64), axis=0, return_index=True, return_inverse=True
    )
    return vertices[first], inverse.reshape(-1)[faces]


def dedupe_faces(faces: np.ndarray) -> np.ndarray:
    """Drop degenerate faces and all but the first of each vertex triple.

    Winding is ignored, so a flipped copy counts as a repeat.
    """
    s = np.sort(faces, axis=1)
    faces = faces[(s[:, 0] != s[:, 1]) & (s[:, 1] != s[:, 2])]
    _, first = np.unique(np.sort(faces, axis=1), axis=0, return_index=True)
    return faces[np.sort(first)]


def simplify(vertices: np.ndarray, faces: np.ndarray, abs_error: float) -> np.ndarray:
    """Fewest faces whose deviation stays within abs_error (mesh units).

    The error says nothing about the edge of a thin flat part, such as the letters of a logo:
    whole letters can go. So use a smaller error where too much of the surface gets lost.
    """
    wanted = KEEP_AREA * surface(vertices, faces)
    for share in (1, 1 / 4, 1 / 16, 1 / 64):
        result = _simplify(vertices, faces, abs_error * share)
        if surface(vertices, result) >= wanted:
            return result
    return faces


def surface(vertices: np.ndarray, faces: np.ndarray) -> float:
    a, b, c = (vertices[faces[:, k]] for k in range(3))
    return float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2)


def _simplify(vertices: np.ndarray, faces: np.ndarray, abs_error: float) -> np.ndarray:
    import meshoptimizer as mo

    if not len(faces) or abs_error <= 0:
        return faces
    index = np.ascontiguousarray(faces, dtype=np.uint32).reshape(-1)
    out = np.empty_like(index)
    n = mo.simplify(
        out,
        index,
        np.ascontiguousarray(vertices, dtype=np.float32),
        target_index_count=0,
        target_error=abs_error,
        options=mo.SIMPLIFY_ERROR_ABSOLUTE,
    )
    # Never empty a part: small details may be entirely below the error.
    return out[:n].reshape(-1, 3).astype(np.int64) if n else faces


def diagonal(vertices: np.ndarray) -> float:
    return float(np.linalg.norm(np.ptp(vertices, axis=0))) if len(vertices) else 0.0


def crease_normals(vertices: np.ndarray, faces: np.ndarray, degrees: float = CREASE_DEG):
    """Per-corner unit normals, shape (F, 3, 3).

    Each corner averages (area-weighted) the faces around its vertex whose
    direction is within `degrees` of its own face.
    """
    tri = vertices[faces]
    area = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    length = np.linalg.norm(area, axis=1, keepdims=True)
    unit = np.divide(area, length, out=np.zeros_like(area), where=length > 0)
    unit[length[:, 0] == 0] = (0.0, 0.0, 1.0)

    corner_vertex = faces.reshape(-1)
    order = np.argsort(corner_vertex, kind="stable")
    counts = np.bincount(corner_vertex, minlength=len(vertices))
    starts = np.cumsum(counts) - counts
    acc = np.zeros((len(corner_vertex), 3))
    corner_face = np.arange(len(corner_vertex)) // 3
    limit = np.cos(np.radians(degrees))
    # Compare every corner with the k-th face around its vertex, for each k.
    active = np.arange(len(corner_vertex))
    for k in range(int(counts.max()) if len(counts) else 0):
        active = active[counts[corner_vertex[active]] > k]
        other = order[starts[corner_vertex[active]] + k] // 3
        near = np.einsum("ij,ij->i", unit[corner_face[active]], unit[other]) >= limit
        acc[active[near]] += area[other[near]]
    size = np.linalg.norm(acc, axis=1, keepdims=True)
    normals = np.where(size > 0, acc / np.where(size > 0, size, 1), unit[corner_face])
    return normals.reshape(-1, 3, 3)


def compact(vertices: np.ndarray, groups: list[np.ndarray]):
    """Drop unreferenced vertices, renumbering every face group."""
    used, inverse = np.unique(np.concatenate(groups).reshape(-1), return_inverse=True)
    inverse = inverse.reshape(-1, 3)
    cuts = np.cumsum([len(g) for g in groups])[:-1]
    return vertices[used], np.split(inverse, cuts)


def slim_groups(vertices: np.ndarray, groups: list[np.ndarray], error: float):
    """Weld, dedupe and simplify face groups (one per material) together."""
    cuts = np.cumsum([len(g) for g in groups])[:-1]
    vertices, faces = weld(vertices, np.concatenate(groups))
    limit = diagonal(vertices) * error
    out = [simplify(vertices, dedupe_faces(g), limit) for g in np.split(faces, cuts)]
    return compact(vertices, out)


# --- COLLADA ----------------------------------------------------------------
# The vendor files come from one generator (one <geometry>, or one per material),
# so strict patterns are enough; anything else is reported and left alone rather
# than guessed at.
_GEOMETRY = re.compile(r'(<geometry id="([^"]+)"[^>]*><mesh>)(.*?)(</mesh>)', re.S)
_POSITIONS = re.compile(
    r'<source id="([^"]+)"><float_array id="[^"]+" count="\d+">([^<]*)</float_array>'
)
_VERTICES = re.compile(
    r'<vertices id="([^"]+)"><input semantic="POSITION" source="#([^"]+)"/></vertices>'
)
_TRIANGLES = re.compile(
    r"<triangles ([^>]*)>"
    r'<input semantic="VERTEX" source="#([^"]+)" offset="0"/>'
    r'<input semantic="NORMAL" source="#[^"]+" offset="1"/>'
    r"<p>([^<]*)</p></triangles>"
)


class Unsupported(ValueError):
    """Not a file this tool knows how to rewrite."""


def is_slim(text: str) -> bool:
    return MARKER in text[:2048]


def _read_mesh(mesh: str):
    positions = _POSITIONS.search(mesh)
    link = _VERTICES.search(mesh)
    triangles = _TRIANGLES.findall(mesh)
    if (
        not positions
        or not link
        or link.group(2) != positions.group(1)
        or not triangles
        or len(triangles) != mesh.count("<triangles")
        or any(ref != link.group(1) for _, ref, _ in triangles)
        or re.search(r"<(polylist|polygons|lines)", mesh)
    ):
        raise Unsupported("unexpected COLLADA layout")
    vertices = np.fromstring(positions.group(2), sep=" ").reshape(-1, 3)
    groups = []
    for attrs, _, p in triangles:
        attr = dict(re.findall(r'(\w+)="([^"]*)"', attrs))
        index = np.fromstring(p, dtype=np.int64, sep=" ").reshape(-1, 6)[:, ::2]
        if len(index) != int(attr["count"]) or index.max(initial=0) >= len(vertices):
            raise Unsupported("inconsistent triangle data")
        groups.append((attr["material"], index))
    return vertices, groups


def read_dae(text: str):
    """-> (vertices, [(geometry number, material symbol, faces)])."""
    meshes = _GEOMETRY.findall(text)
    if not meshes or len(meshes) != text.count("<geometry "):
        raise Unsupported("unexpected COLLADA layout")
    if "<matrix" in text or "<translate" in text or "<scale" in text:
        raise Unsupported("node transforms")
    vertices, out, offset = [], [], 0
    for number, (_, _, mesh, _) in enumerate(meshes):
        v, groups = _read_mesh(mesh)
        vertices.append(v)
        out += [(number, material, f + offset) for material, f in groups]
        offset += len(v)
    return np.concatenate(vertices), out


def _source(name: str, values: np.ndarray, fmt: str) -> str:
    data = " ".join([fmt % v for v in (values + 0.0).reshape(-1).tolist()])
    return (
        f'<source id="{name}"><float_array id="{name}-a" count="{values.size}">{data}'
        f"</float_array><technique_common>"
        f'<accessor source="#{name}-a" count="{len(values)}" stride="3">'
        '<param name="X" type="float"/><param name="Y" type="float"/>'
        '<param name="Z" type="float"/></accessor></technique_common></source>\n'
    )


def _write_mesh(name: str, vertices: np.ndarray, groups) -> str:
    vertices, faces = compact(vertices, [f for _, f in groups])
    normals = np.concatenate([crease_normals(vertices, f) for f in faces])
    unique, index = np.unique(
        np.round(normals.reshape(-1, 3), 3) + 0.0, axis=0, return_inverse=True
    )
    index = index.reshape(-1, 3)
    body = [
        "\n",
        _source(f"{name}-pos", vertices, "%.6g"),
        _source(f"{name}-norm", np.concatenate([unique, -unique]), "%.3g"),
        f'<vertices id="{name}-verts"><input semantic="POSITION" '
        f'source="#{name}-pos"/></vertices>\n',
    ]
    start = 0
    for (material, _), f in zip(groups, faces):
        n = index[start : start + len(f)]
        start += len(f)
        front = np.stack([f, n], axis=2)
        back = np.stack([f, n + len(unique)], axis=2)[:, ::-1]
        p = " ".join(map(str, np.concatenate([front, back]).reshape(-1).tolist()))
        body.append(
            f'<triangles count="{2 * len(f)}" material="{material}">'
            f'<input semantic="VERTEX" source="#{name}-verts" offset="0"/>'
            f'<input semantic="NORMAL" source="#{name}-norm" offset="1"/>'
            f"<p>{p}</p></triangles>\n"
        )
    return "".join(body)


def write_dae(text: str, vertices: np.ndarray, groups) -> str:
    """Replace the meshes of `text`, keeping its header, materials and scene."""
    number = -1

    def mesh(m: re.Match) -> str:
        nonlocal number
        number += 1
        mine = [(material, f) for n, material, f in groups if n == number]
        return m.group(1) + _write_mesh(m.group(2), vertices, mine) + m.group(4)

    text = _GEOMETRY.sub(mesh, text)
    tag = f"<contributor><authoring_tool>{MARKER}</authoring_tool></contributor>"
    return text.replace("<asset>", "<asset>" + tag, 1)


def slim_dae(data: bytes, error: float) -> tuple[bytes, int, int]:
    text = data.decode("utf-8")
    if is_slim(text):
        raise Unsupported("already slim")
    vertices, groups = read_dae(text)
    before = sum(len(f) for _, _, f in groups)
    vertices, faces = slim_groups(vertices, [f for _, _, f in groups], error)
    # Keep every part, even one that was entirely degenerate: the scene names it.
    groups = [
        (n, m, f if len(f) else np.zeros((1, 3), np.int64))
        for (n, m, _), f in zip(groups, faces)
    ]
    out = write_dae(text, vertices, groups)
    return out.encode("utf-8"), before, 2 * sum(len(f) for _, _, f in groups)


# --- binary STL ---------------------------------------------------------------
_STL = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])


def slim_stl(data: bytes, error: float) -> tuple[bytes, int, int]:
    count = int.from_bytes(data[80:84], "little")
    if len(data) != 84 + 50 * count:
        raise Unsupported("not a binary STL")
    if data.startswith(MARKER.encode()):
        raise Unsupported("already slim")
    tri = np.frombuffer(data, _STL, offset=84)["v"].astype(np.float64)
    faces = np.arange(3 * count).reshape(-1, 3)
    vertices, (faces,) = slim_groups(tri.reshape(-1, 3), [faces], error)
    out = np.zeros(len(faces), _STL)
    out["v"] = vertices[faces]
    out["n"] = crease_normals(vertices, faces, 0.0)[:, 0]
    head = MARKER.encode().ljust(80, b"\0") + len(faces).to_bytes(4, "little")
    return head + out.tobytes(), count, len(faces)


# --- files --------------------------------------------------------------------
def daegz(data: bytes) -> bytes:
    """Compress exactly like the git filter's clean command.

    Python's gzip module produces different bytes, and git would then report
    every file as modified after a checkout.
    """
    return subprocess.run(
        ["gzip", "-n", "-9"], input=data, stdout=subprocess.PIPE, check=True
    ).stdout


def slim_file(paths: list[Path], error: float):
    """Slim one file; identical copies (`paths[1:]`) get the same result."""
    src = paths[0]
    raw = src.read_bytes()
    zipped = raw.startswith(GZIP_MAGIC)
    data = gzip.decompress(raw) if zipped else raw
    try:
        fn = slim_dae if src.suffix.lower() == ".dae" else slim_stl
        out, before, after = fn(data, error)
    except Unsupported as exc:
        return src, str(exc), 0, 0, len(data), len(data), len(paths)
    packed = daegz(out) if zipped else out
    for p in paths:
        p.write_bytes(packed)
    return src, "ok", before, after, len(data), len(out), len(paths)


def find_visuals(root: Path) -> list[Path]:
    return sorted(
        p
        for p in root.rglob("*")
        if p.suffix.lower() in (".dae", ".stl") and "visual" in p.relative_to(root).parts
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("root", type=Path, help="description package directory")
    ap.add_argument("--error", type=float, default=DEFAULT_ERROR,
                    help="max deviation as a fraction of the mesh diagonal "
                         f"(default {DEFAULT_ERROR})")
    ap.add_argument("--jobs", type=int, default=1, help="parallel processes")
    args = ap.parse_args()

    copies: dict[str, list[Path]] = {}
    for p in find_visuals(args.root):
        copies.setdefault(hashlib.sha256(p.read_bytes()).hexdigest(), []).append(p)
    if not copies:
        print("No visual meshes found.", file=sys.stderr)
        return 1

    tot = [0, 0, 0, 0]
    skipped = failed = done = 0
    with ProcessPoolExecutor(args.jobs) as pool:
        jobs = [pool.submit(slim_file, paths, args.error) for paths in copies.values()]
        for job in jobs:
            src, status, *nums, n = job.result()
            if status == "ok":
                done += n
            elif status == "already slim":
                skipped += n
            else:
                failed += n
                print(f"  not converted: {src}: {status}", file=sys.stderr)
            tot = [t + v * n for t, v in zip(tot, nums)]
    print(f"{args.root.name}: {done} slimmed, {skipped} already slim, {failed} not "
          f"converted | triangles {tot[0]:,} -> {tot[1]:,} | "
          f"unpacked {tot[2] / 1e6:,.0f} -> {tot[3] / 1e6:,.0f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
