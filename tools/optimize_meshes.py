#!/usr/bin/env python3
"""Convert COLLADA (.dae) and visual STL (.stl) robot meshes to compact glTF-binary.

Why: vendor visual meshes ship as raw COLLADA XML. FANUC/KUKA links reach
30-116 MiB each, which blows the 5 MiB mesh cap (HTTP 413 in the viewer) and,
for the ones that do load, parses slowly. Welding vertices, dropping duplicate
faces, simplifying within a small error bound and re-encoding as binary glTF
makes them small enough for the web viewer to render every robot fast.

Output: a parallel  <out>/<pkg>/<rel>.glb  tree plus a manifest.json mapping
each original "<pkg>/<rel>.dae" to its optimized "<pkg>/<rel>.glb". The backend
serves this tree at /meshes-opt (uncapped -- the GLBs are tiny) and the frontend
swaps in the GLB whenever the manifest lists it (falling back to the .dae
otherwise), so nothing breaks for meshes that were not converted.

Pipeline per file:
  1. trimesh loads the file.
  2. mesh_slim welds vertices, drops duplicate faces (the vendor files store a
     flipped copy of each; a double-sided material replaces it) and simplifies.
     Files mesh_slim.py already simplified are not simplified a second time.
     Textured meshes are only welded, so their UVs stay intact.
  3. export to binary glTF (.glb).
  4. if `gltf-transform` is on PATH, Draco-compress in place (lossless) for an
     extra 5-10x. Install once (optional):  npm i -g @gltf-transform/cli

Low-RAM friendly: processes one mesh at a time, skips already-converted files
(unless --force), and --max-input-mb skips the very largest inputs to avoid OOM
while loading them into trimesh.

Usage (run from anywhere; output defaults to <repo>/meshes-opt):
  python3 optimize_meshes.py                       # all *_description(s) pkgs
  python3 optimize_meshes.py --packages fanuc_robot_descriptions kuka_eki ...
  python3 optimize_meshes.py --out /tmp/meshes-opt --max-input-mb 150
  python3 optimize_meshes.py --no-draco            # weld+GLB only, skip Draco

Requires: trimesh, a COLLADA backend and meshoptimizer
(`pip install trimesh pycollada numpy meshoptimizer`).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import mesh_slim
import numpy as np
from mesh_files import glb_of, used_meshes

MiB = 1024 * 1024

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = REPO_ROOT / "meshes-opt"


def discover_packages(explicit: list[str] | None) -> dict[str, str]:
    """Map package name -> share directory for the packages to scan.

    With --packages, resolve exactly those. Otherwise auto-pick every ament
    package whose name ends in `_description`/`_descriptions` (the convention
    robot mesh packages follow).
    """
    from ament_index_python.packages import (
        get_package_share_directory,
        get_packages_with_prefixes,
    )

    if explicit:
        out = {}
        for name in explicit:
            try:
                out[name] = get_package_share_directory(name)
            except Exception as exc:  # noqa: BLE001
                print(f"  ! skip {name}: {exc}", file=sys.stderr)
        return out

    names = [
        n
        for n in get_packages_with_prefixes()
        if n.endswith("_description") or n.endswith("_descriptions")
    ]
    # Some names are registered in the ament index without an installed share
    # dir (stale/partial overlays). Resolve quietly and keep only real dirs.
    import warnings

    out = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for n in sorted(names):
            try:
                share = get_package_share_directory(n)
            except Exception:  # noqa: BLE001
                continue
            if os.path.isdir(share):
                out[n] = share
    return out


def find_meshes(package: str, share_dir: Path) -> list[Path]:
    """The meshes of a package that the catalog uses."""
    used = (mesh.split("/", 1) for mesh in sorted(used_meshes()))
    paths = [share_dir / path for name, path in used if name == package]
    return [path for path in paths if path.is_file()]


def have_gltf_transform() -> bool:
    return shutil.which("gltf-transform") is not None


def draco_compress(glb_path: Path) -> bool:
    """Draco-compress a GLB in place via gltf-transform. Returns success."""
    try:
        with tempfile.NamedTemporaryFile(suffix=".glb", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        proc = subprocess.run(
            ["gltf-transform", "draco", str(glb_path), str(tmp_path)],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and tmp_path.stat().st_size > 0:
            shutil.move(str(tmp_path), str(glb_path))
            return True
        print(f"    draco failed ({proc.returncode}): {proc.stderr.strip()[:200]}",
              file=sys.stderr)
        tmp_path.unlink(missing_ok=True)
        return False
    except Exception as exc:  # noqa: BLE001
        print(f"    draco error: {exc}", file=sys.stderr)
        return False


def web_mesh(geom, abs_error: float):
    """Welded, deduplicated, simplified, double-sided copy of a trimesh mesh."""
    import trimesh

    vertices, faces = mesh_slim.weld(
        np.asarray(geom.vertices), np.asarray(geom.faces, dtype=np.int64)
    )
    faces = mesh_slim.simplify(vertices, mesh_slim.dedupe_faces(faces), abs_error)
    if not len(faces):
        return None  # nothing but degenerate triangles
    # glTF has one normal per vertex, so split vertices along sharp edges.
    normals = np.rint(mesh_slim.crease_normals(vertices, faces) * 1000).reshape(-1, 3)
    corners = np.column_stack([faces.reshape(-1), normals]).astype(np.int64)
    corners, index = np.unique(corners, axis=0, return_inverse=True)

    material = getattr(geom.visual, "material", None)
    if hasattr(material, "to_pbr"):
        material = material.to_pbr()
    if isinstance(material, trimesh.visual.material.PBRMaterial):
        material = material.copy()
    else:
        material = trimesh.visual.material.PBRMaterial()
    material.doubleSided = True
    return trimesh.Trimesh(
        vertices=vertices[corners[:, 0]],
        faces=index.reshape(-1, 3),
        vertex_normals=corners[:, 1:] / 1000.0,
        visual=trimesh.visual.TextureVisuals(material=material),
        process=False,
    )


def is_textured(geom) -> bool:
    material = getattr(geom.visual, "material", None)
    return any(
        getattr(material, name, None) is not None
        for name in ("image", "baseColorTexture")
    )


def convert_one(
    src: Path, dst: Path, use_draco: bool, error: float = mesh_slim.DEFAULT_ERROR
) -> tuple[bool, str]:
    """Convert a single mesh to .glb. (ok, message). An .stl has no colors: the viewer adds them."""
    import trimesh

    try:
        scene = trimesh.load(src, force="scene")
        with src.open("rb") as fh:
            if mesh_slim.is_slim(fh.read(2048).decode("utf-8", "replace")):
                error = 0.0  # simplified already; do not add a second error
        meshes = {
            name: geom
            for name, geom in scene.geometry.items()
            if isinstance(geom, trimesh.Trimesh)
        }
        limit = error * max(
            (mesh_slim.diagonal(g.vertices) for g in meshes.values()), default=0.0
        )
        for name, geom in meshes.items():
            if is_textured(geom):
                geom.merge_vertices()
                continue
            slim = web_mesh(geom, limit)
            if slim is None:
                scene.delete_geometry(name)
            else:
                scene.geometry[name] = slim
    except Exception as exc:  # noqa: BLE001
        return False, f"load: {exc}"

    try:
        data = scene.export(file_type="glb")
    except Exception as exc:  # noqa: BLE001
        return False, f"export: {exc}"

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)

    if use_draco:
        draco_compress(dst)  # best-effort; the plain GLB stands on its own
    return True, "ok"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--packages", nargs="*", help="package names (default: all "
                    "*_description(s) packages)")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="output dir "
                    f"(default: {DEFAULT_OUT})")
    ap.add_argument("--max-input-mb", type=float, default=0.0,
                    help="skip files larger than this (0 = no limit)")
    ap.add_argument("--force", action="store_true",
                    help="re-convert even if the .glb already exists")
    ap.add_argument("--no-draco", action="store_true",
                    help="skip Draco compression (weld + GLB only)")
    ap.add_argument("--error", type=float, default=mesh_slim.DEFAULT_ERROR,
                    help="max simplification error as a fraction of the mesh "
                         f"diagonal (default {mesh_slim.DEFAULT_ERROR}; 0 = off)")
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    use_draco = not args.no_draco and have_gltf_transform()
    if not args.no_draco and not use_draco:
        print("note: gltf-transform not found -> emitting GLB without "
              "Draco. Install for max compression:  npm i -g @gltf-transform/cli")

    pkgs = discover_packages(args.packages)
    if not pkgs:
        print("No packages found.", file=sys.stderr)
        return 1
    print(f"Optimizing meshes from {len(pkgs)} package(s) -> {out_dir} "
          f"(draco={'on' if use_draco else 'off'})")

    # Load any existing manifest so repeated/partial runs accumulate.
    manifest_path = out_dir / "manifest.json"
    meshes: dict[str, str] = {}
    if manifest_path.is_file():
        try:
            meshes = json.loads(manifest_path.read_text()).get("meshes", {})
        except Exception:  # noqa: BLE001
            meshes = {}

    n_ok = n_skip = n_fail = 0
    max_bytes = args.max_input_mb * MiB

    for pkg, share in pkgs.items():
        share_dir = Path(share)
        files = find_meshes(pkg, share_dir)
        if not files:
            continue
        print(f"\n[{pkg}] {len(files)} meshes under {share_dir}")
        for src in files:
            rel = src.relative_to(share_dir).as_posix()
            key = f"{pkg}/{rel}"
            glb_rel = glb_of(key)
            dst = out_dir / glb_rel

            in_mb = src.stat().st_size / MiB
            if max_bytes and src.stat().st_size > max_bytes:
                print(f"  skip (>{args.max_input_mb} MiB, {in_mb:.0f}) {rel}")
                n_skip += 1
                continue
            if dst.is_file() and not args.force:
                meshes[key] = glb_rel
                n_skip += 1
                continue

            ok, msg = convert_one(src, dst, use_draco, args.error)
            if ok:
                out_mb = dst.stat().st_size / MiB
                meshes[key] = glb_rel
                n_ok += 1
                print(f"  ok {rel}  {in_mb:.1f} -> {out_mb:.2f} MiB")
            else:
                n_fail += 1
                print(f"  FAIL {rel}: {msg}", file=sys.stderr)

        # Persist after each package so an interrupted run keeps its progress.
        out_dir.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(
            {"version": 1, "meshes": meshes}, indent=2))

    print(f"\nDone: {n_ok} converted, {n_skip} skipped, {n_fail} failed. "
          f"Manifest: {manifest_path} ({len(meshes)} entries)")
    return 0 if n_fail == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
