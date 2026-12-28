"""Write the app as files, for a website without a server.

Every answer of the server that the page needs is made ahead, by the same code. So the website
shows and downloads the same as the app on a computer.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path

from rdsa.assembly import Assembly
from rdsa.catalog import Catalog, Part
from rdsa.catalog.answers import brands_json, part_json
from rdsa.export import package_name, package_zip
from rdsa.server.files import in_package

MESH = re.compile(r'filename="package://([^"]+)"')


def assemblies(catalog: Catalog) -> list[Assembly]:
    """Every part alone, and every arm with every end-effector and base."""
    of = {kind: [part for part in catalog.parts if part.type == kind]
          for kind in ("arm", "end_effector", "base")}
    alone = [(part,) for part in of["end_effector"] + of["base"]]
    combined = product(of["arm"], [None, *of["end_effector"]], [None, *of["base"]])
    return [Assembly.of(*filter(None, parts)) for parts in [*alone, *combined]]


def write_model(assembly: Assembly, folder: Path) -> set[str]:
    """Write the URDF and the package. Returns the meshes it needs, as <package>/<path>."""
    urdf = assembly.urdf()
    (folder / f"{assembly.id}.urdf").write_text(urdf, encoding="utf-8")
    (folder / f"{package_name(assembly)}.zip").write_bytes(package_zip(assembly))
    return set(MESH.findall(urdf))


def write_meshes(used: set[str], out: Path, bundle: Path) -> None:
    """The small meshes of the bundle, and the originals of those that are not in it."""
    small = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))["meshes"]
    small = {mesh: small[mesh] for mesh in sorted(used & small.keys())}
    # They are slow to load and many times as large, so somebody forgot the bundle.
    slow = sorted(mesh for mesh in used - small.keys() if mesh.lower().endswith(".dae"))
    if slow:
        raise ValueError(f"{len(slow)} meshes are not in the bundle, such as {slow[0]}")
    for path in small.values():
        copy(bundle / path, out / "meshes-opt" / path)
    (out / "meshes-opt/manifest.json").write_text(json.dumps({"meshes": small}))
    for mesh in sorted(used - small.keys()):
        source = in_package(*mesh.split("/", 1))
        if source is None:
            raise ValueError(f"there is no mesh {mesh}")
        copy(source, out / "meshes" / mesh)


def copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)  # not a link, and readable for everyone


def write_picture(part: Part, folder: Path) -> None:
    if part.image.is_file():
        copy(part.image, folder / part.id / f"image{part.image.suffix}")


def write_site(catalog: Catalog, out: Path, page: Path, bundle: Path) -> int:
    """Fill the empty folder "out". Returns the number of models."""
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"{out} is not empty")
    models = assemblies(catalog)
    if len({model.id for model in models}) < len(models):
        raise ValueError("two assemblies have the same id")
    shutil.copytree(page, out, dirs_exist_ok=True, copy_function=shutil.copyfile)
    folder = out / "data/models"
    folder.mkdir(parents=True)
    for name, content in (("robots", [part_json(part) for part in catalog.parts]),
                          ("categories", brands_json(catalog))):
        (out / f"data/{name}.json").write_text(json.dumps(content), encoding="utf-8")
    for part in catalog.parts:
        write_picture(part, out / "data/robots")
    # Threads are enough, because xacro is a program of its own.
    with ThreadPoolExecutor(os.cpu_count()) as pool:
        meshes = pool.map(write_model, models, [folder] * len(models))
        write_meshes(set().union(*meshes), out, bundle)
    return len(models)
