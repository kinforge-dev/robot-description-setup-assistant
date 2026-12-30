"""Write the website with one description per part, in place of one per assembly.

    python3 prototypes/composition/parts.py OUT --page PAGE --meshes meshes-opt [--only ID...]

A copy of rdsa/rdsa/hosted, in which only the models differ. Needs the same environment.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from rdsa.assembly import Assembly
from rdsa.assembly.meshes import mesh_problems
from rdsa.assembly.tree import tree_problems
from rdsa.catalog import Catalog, Part
from rdsa.catalog.answers import brands_json, part_json
from rdsa.sources import source_of

from rdsa import export, hosted

ORIGIN = '<origin xyz="0 0 0" rpy="0 0 0"/>'


def split(part: Part) -> tuple[str, str]:
    """The lines of the assembly file that belong to this part: its include, and its macro."""
    text = Assembly.of(part).xacro()
    include, = re.findall(r"<xacro:include .*/>", text)
    call = text.split('<link name="world"/>\n', 1)[1].removesuffix("</robot>\n").strip("\n")
    parent = '<parent link="world"/>' if part.root else 'parent="world"'
    assert call.count(parent) == 1 and call.count(ORIGIN) == 1, part.id
    call = call.replace(parent, parent.replace("world", "@parent@"))
    return include, call.replace(ORIGIN, '<origin xyz="@xyz@" rpy="@rpy@"/>')


def expand(include: str, call: str) -> str:
    """The macro after xacro, where the prefix, the parent and the offset are still open."""
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "part.xacro").write_text(
            '<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="part">\n'
            f'<xacro:arg name="prefix" default=""/>\n{include}\n{call}\n</robot>', encoding="utf-8")
        text = subprocess.run(["xacro", "part.xacro", "prefix:=@prefix@"], cwd=folder, check=True,
                              capture_output=True, text=True, timeout=60).stdout
    return text.split('<robot name="part">', 1)[1].rsplit("</robot>", 1)[0].strip("\n")


def package_facts(name: str, repository: str | None) -> dict:
    source = source_of(name)
    lines = export.repos_file({name: source}).splitlines()[1:]
    return {
        "line": export.package_line(name, repository, source),
        "repository": "\n".join(lines[1:5]) if source else "",
        "warning": next((line for line in lines if line.startswith("#")), ""),
        "compressed": bool(source and source.compressed),
    }


def camera(part: Part, on_base: bool) -> list[str]:
    """Distance and height of the camera of RViz, with the same rounding as Python."""
    base = SimpleNamespace(type="base")
    parts = [part] if part.type == "base" or not on_base else [part, base]
    view = export.view(SimpleNamespace(parts=parts))
    return [f"{view['distance']:.2f}", f"{view['height']:.2f}"]


def describe(part: Part) -> dict:
    include, call = split(part)
    urdf = expand(include, call)
    whole = '<robot name="part"><link name="world"/>' + urdf + "</robot>"
    for prefix in ("", "left_"):
        text = (whole.replace("@prefix@", prefix).replace("@parent@", "world")
                .replace("@xyz@", "0 0 0").replace("@rpy@", "0 0 0"))
        problems = tree_problems(text) + mesh_problems(text)
        if problems:
            raise ValueError(f"{part.id}: {'; '.join(problems)}")
    robot = ET.fromstring(whole)
    packages = sorted({part.package, *(mesh.split("/")[0] for mesh in hosted.MESH.findall(urdf))})
    facts = {
        "version": 1,
        "id": part.id,
        "type": part.type,
        "name": part.name,
        "package": part.package,
        "packages": {name: package_facts(name, part.repository if name == part.package else None)
                     for name in packages},
        "view": {"alone": camera(part, False), "base": camera(part, True)},
        "flange": part.flange,
        "flange_rpy": part.flange_rpy,
        "links": [link.get("name") for link in robot.findall("link")[1:]],
        "joints": [joint.get("name") for joint in robot.findall("joint")],
        "include": include,
        "xacro": call,
        "urdf": urdf,
    }
    text = json.dumps(facts, sort_keys=True).encode()
    return {**facts, "revision": hashlib.sha256(text).hexdigest()[:16]}


def templates() -> dict:
    """The texts of rdsa/rdsa/export, with tokens for what differs."""
    values = {key: f"@{key}@" for key in ("name", "robot", "title", "depends", "packages")}
    rviz = export.RVIZ.replace("{distance:.2f}", "@distance@").replace("{height:.2f}", "@height@")
    empty = export.repos_file({}).splitlines()
    return {
        "unpack": export.UNPACK,
        "repos": export.repos_file({"x": source_of("rdsa_parts")}).splitlines()[:2],
        "no_repos": empty,
        "files": {
            "package.xml": export.PACKAGE_XML.format(**{**values, "title": "@title_xml@"}),
            "CMakeLists.txt": export.CMAKE.format(**values),
            "launch/view.launch.py": export.LAUNCH.format(**values),
            "rviz/view.rviz": rviz,
            "README.md": export.README.format(
                **values, clone="@unpack@vcs import src < src/@name@/dependencies.repos"),
        },
    }


def write_site(catalog: Catalog, out: Path, page: Path, bundle: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    assert not any(out.iterdir()), f"{out} is not empty"
    catalog = Catalog(catalog.brands, [part for part in catalog.parts
                                       if not hosted.own_terms(part, bundle / "licenses")])
    shutil.copytree(page, out, dirs_exist_ok=True, copy_function=shutil.copyfile)
    folder = out / "data/parts"
    folder.mkdir(parents=True)
    for name, content in (("robots", [part_json(part) for part in catalog.parts]),
                          ("categories", brands_json(catalog)), ("templates", templates())):
        (out / f"data/{name}.json").write_text(json.dumps(content), encoding="utf-8")
    used: set[str] = set()
    with ThreadPoolExecutor(os.cpu_count()) as pool:
        for part, facts in zip(catalog.parts, pool.map(describe, catalog.parts)):
            hosted.write_picture(part, out / "data/robots")
            (folder / f"{part.id}.json").write_text(json.dumps(facts), encoding="utf-8")
            used.update(hosted.MESH.findall(facts["urdf"]))
    hosted.write_licenses(used, bundle / "licenses", out)
    hosted.write_meshes(used, out, bundle)
    return len(catalog.parts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--page", type=Path, required=True)
    parser.add_argument("--meshes", type=Path, required=True)
    parser.add_argument("--only", nargs="+", metavar="ID")
    args = parser.parse_args()
    catalog = Catalog.installed()
    if args.only:
        catalog = Catalog(catalog.brands, [part for part in catalog.parts if part.id in args.only])
        catalog.brands[:] = [brand for brand in catalog.brands
                             if brand.id in {part.brand for part in catalog.parts}]
    print(write_site(catalog, args.out, args.page, args.meshes), "parts in", args.out)


if __name__ == "__main__":
    main()
