#!/usr/bin/env python3
"""Know which web meshes (.glb) belong to which robot meshes (.dae, .stl).

Every mesh gets an id made of its content, the textures of its package and the converter.
A bundle stores these ids in sources.json, so meshes that did not change can be reused.
The id of a bundle also covers the license texts in it. So a change of only these gives a new
bundle, but converts no mesh again.

Only the meshes in used-meshes.txt count. used_meshes.py writes it from the catalog.

    python3 tools/mesh_files.py id            # id of the bundle for this checkout
    python3 tools/mesh_files.py packages      # names of the ROS packages with the meshes
    python3 tools/mesh_files.py prune <dir>   # delete the .glb that are out of date
    python3 tools/mesh_files.py finish <dir>  # check the .glb, add the lists and the licenses

Used by mesh-bundle.sh. Reads the commits that are checked out, not uncommitted changes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# ROS package -> (submodule, folder of the package in it)
PACKAGES = {
    "abb_robot_descriptions": ("vendor/abb_robot_descriptions", ""),
    **{f"fanuc_{series}_description": ("vendor/fanuc_description", f"fanuc_{series}_description/")
       for series in ("cr", "crx", "lrmate", "m10", "m20", "m710", "m800", "m810", "paint",
                      "r1000ia", "r2000")},
    **{f"kuka_{series}_support": ("vendor/kroshu_kuka_robot_descriptions",
                                 f"kuka_{series}_support/")
       for series in ("agilus", "cybertech", "fortec", "iontec", "lbr_iico", "lbr_iisy",
                      "quantec")},
    "kuka_extra_descriptions": ("vendor/kuka_robot_descriptions", ""),
    **{f"motoman_{series}_support": ("vendor/motoman_ros2_support_packages",
                                    f"motoman_{series}_support/")
       for series in ("ar2010", "gp4", "gp7", "gp8", "gp8l", "gp12", "gp20hl", "gp25",
                      "gp50", "gp70l", "gp88", "gp110", "gp165r", "gp180", "gp200r", "gp215",
                      "gp225", "gp250", "hc10", "hc20", "ma2010", "mh5", "mh12", "mh50",
                      "mh110", "motomini", "mpx1950", "ms210", "sia5d", "sia10d", "sia10f",
                      "sia20d", "sia30d", "sia50", "up50n")},
    "robotiq_description": ("vendor/ros2_robotiq_gripper", "robotiq_description/"),
    "ur_description": ("vendor/ur_robot_descriptions", ""),
}
USED = "tools/used-meshes.txt"  # "<package>/<path>" of the meshes that the catalog uses
CONVERTER = ["tools/optimize_meshes.py", "tools/mesh_slim.py", "tools/mesh-tools.txt"]
LICENSE_FILE = re.compile(r"(^|/)(LICENSE[^/]*|LICENSES/.*|NOTICE[^/]*|THIRD_PARTY\.md)$")
TEXTURES = (".png", ".jpg", ".jpeg", ".tga", ".bmp", ".tif", ".tiff")


def digest(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def committed_files(submodule: Path) -> dict[str, str]:
    """Path -> content id of every file in the commit that is checked out."""
    # In a submodule that is not set up, git would answer for the parent repository.
    if not (submodule / ".git").exists():
        raise SystemExit(f"{submodule} is not set up. Run ./bootstrap.sh first.")
    command = ["git", "-C", str(submodule), "ls-tree", "-r", "-z", "HEAD"]
    listing = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    entries = (line.split("\t", 1) for line in listing.split("\0") if line)
    return {path: info.split()[2] for info, path in entries}


def used_meshes(repo: Path = REPO) -> set[str]:
    return set((repo / USED).read_text(encoding="utf-8").split())


def mesh_ids(repo: Path = REPO) -> dict[str, str]:
    """"<package>/<path>" -> id, for every mesh to convert."""
    used = used_meshes(repo)
    converter = digest(*((repo / path).read_text() for path in CONVERTER))
    ids = {}
    for package, (submodule, folder) in PACKAGES.items():
        files = {path[len(folder):]: blob for path, blob in
                 committed_files(repo / submodule).items() if path.startswith(folder)}
        textures = [f"{blob} {path}" for path, blob in sorted(files.items())
                    if path.lower().endswith(TEXTURES)]
        shared = digest(converter, *textures)
        for path, blob in files.items():
            if f"{package}/{path}" in used:
                ids[f"{package}/{path}"] = digest(shared, blob)
    return dict(sorted(ids.items()))


def license_files(repo: Path = REPO) -> dict[str, Path]:
    """"<package>/<path>" -> file, for every license text that must go with the meshes.

    The path is the one in the package. So a file next to meshes is found next to them.
    """
    # Also those of this repository, for the page and the Draco decoder in it.
    found = {f"rdsa/{name}": repo / name for name in ("LICENSE", "LICENSES/Apache-2.0.txt")}
    folders: dict[str, set[str]] = {}
    for submodule, folder in PACKAGES.values():
        folders.setdefault(submodule, set()).add(folder)
    for package, (submodule, folder) in PACKAGES.items():
        source = repo / submodule
        others = tuple(folders[submodule] - {folder, ""})
        files = {name: source / name for name in committed_files(source)
                 if LICENSE_FILE.search(name) and not name.startswith(others)}
        # The license of the package itself counts more than the one of the whole repository.
        files |= {name[len(folder):]: path for name, path in files.items()
                  if folder and name.startswith(folder)}
        if not files:  # this repository has the texts for it
            files = {path.name: path for path in (repo / "LICENSES" / source.name).glob("*")}
        if not files:
            raise SystemExit(f"{submodule} has no license file")
        found |= {f"{package}/{name}": path for name, path in files.items()
                  if not (folder and name.startswith(folder))}
    return dict(sorted(found.items()))


def bundle_id(ids: dict[str, str], licenses: dict[str, Path]) -> str:
    return digest(*(f"{mesh} {mesh_id}" for mesh, mesh_id in sorted(ids.items())),
                  *(f"{name} {hashlib.sha256(path.read_bytes()).hexdigest()}"
                    for name, path in sorted(licenses.items())))


def is_converted(path: str) -> bool:
    """Not the .stl of a collision shape: it is small, and rarely looked at."""
    return path.endswith(".dae") or path.endswith(".stl") and "/visual/" in path


def glb_of(mesh: str) -> str:
    """a.dae -> a.glb, but a.stl -> a.stl.glb, because a folder can hold both."""
    return mesh.removesuffix(".dae") + ".glb"


def mesh_of(glb: str) -> str:
    mesh = glb.removesuffix(".glb")
    return mesh if mesh.endswith(".stl") else mesh + ".dae"


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def write_lists(out: Path, ids: dict[str, str]) -> None:
    """Write what the viewer reads (manifest.json) and what prune reads (sources.json)."""
    glbs = sorted(path.relative_to(out).as_posix() for path in out.rglob("*.glb"))
    meshes = {mesh_of(glb): glb for glb in glbs}
    sources = {mesh: ids[mesh] for mesh in meshes if mesh in ids}
    out.mkdir(parents=True, exist_ok=True)
    for name, content in (("manifest.json", {"version": 1, "meshes": meshes}),
                          ("sources.json", sources)):
        (out / name).write_text(json.dumps(content, indent=2) + "\n")


def prune(out: Path, ids: dict[str, str]) -> int:
    """Delete every .glb that was not made from the current mesh. Return how many stay."""
    sources = read_json(out / "sources.json")
    good = {glb_of(mesh) for mesh, mesh_id in ids.items() if sources.get(mesh) == mesh_id}
    for path in list(out.rglob("*.glb")):
        if path.relative_to(out).as_posix() not in good:
            path.unlink()
    write_lists(out, ids)
    return sum(1 for _ in out.rglob("*.glb"))


def record(out: Path, ids: dict[str, str]) -> int:
    """Keep what a stopped or failed conversion made, so that the next one goes on from there.

    Every .glb that is left after prune() was made from the current mesh. A cut-off one is
    deleted, because the converter does not make a file again that is there.
    """
    for mesh in bad_glbs(out, ids):
        (out / glb_of(mesh)).unlink(missing_ok=True)
    write_lists(out, ids)
    return sum(1 for _ in out.rglob("*.glb"))


def bad_glbs(out: Path, ids: dict[str, str]) -> list[str]:
    """Meshes without a complete .glb file."""
    bad = []
    for mesh in ids:
        path = out / glb_of(mesh)
        data = path.read_bytes() if path.is_file() else b""
        # A .glb starts with its name, version and length.
        if data[:4] != b"glTF" or int.from_bytes(data[8:12], "little") != len(data):
            bad.append(mesh)
    return bad


def write_licenses(out: Path, repo: Path = REPO) -> None:
    """Copy the license texts to <out>/licenses/<package>/, because they must go with the meshes."""
    shutil.rmtree(out / "licenses", ignore_errors=True)
    for name, path in license_files(repo).items():
        target = out / "licenses" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["id", "packages", "prune", "record", "finish"])
    parser.add_argument("out", nargs="?", type=Path, default=REPO / "meshes-opt")
    args = parser.parse_args()
    if args.command == "packages":
        print(*PACKAGES, sep="\n")
        return 0
    ids = mesh_ids()
    if args.command == "id":
        print(bundle_id(ids, license_files()))
    elif args.command == "prune":
        print(f"{prune(args.out, ids)} of {len(ids)} meshes can be reused")
    elif args.command == "record":
        print(f"{record(args.out, ids)} of {len(ids)} meshes are converted")
    else:
        bad = bad_glbs(args.out, ids)
        if bad:
            print(f"{len(bad)} meshes have no valid .glb:", *bad, sep="\n  ", file=sys.stderr)
            return 1
        write_lists(args.out, ids)
        write_licenses(args.out)
        print(f"{len(ids)} meshes checked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
