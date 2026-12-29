"""Compare the composed models with those of xacro.

    python3 prototypes/composition/compare.py BASELINE COMPOSED [--moved 80]

1. Every model and package of the website BASELINE (python3 -m rdsa.hosted) with the composed one.
2. Models with offsets and a prefix, which xacro makes here.
3. Recipes that must be refused.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import math
import random
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from rdsa.assembly import Assembly, expand
from rdsa.catalog import Catalog
from rdsa.hosted import assemblies

HERE = Path(__file__).parent
Matrix = list[list[float]]


def compose(site: Path, cases: list[dict]) -> list[dict]:
    done = subprocess.run(["node", HERE / "compose_cli.js", site / "data"], check=True, text=True,
                          input=json.dumps(cases), capture_output=True)
    return [json.loads(line) for line in done.stdout.splitlines()]


def same_xml(a: str, b: str) -> bool:
    """Comments, white space and the order of attributes do not count."""
    return ET.canonicalize(a, strip_text=True) == ET.canonicalize(b, strip_text=True)


def times(a: Matrix, b: Matrix) -> Matrix:
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def pose(origin: ET.Element | None) -> Matrix:
    def three(name: str) -> list[float]:
        text = origin.get(name) if origin is not None else None
        return [float(value) for value in (text or "0 0 0").split()]
    (x, y, z), (r, p, w) = three("xyz"), three("rpy")
    cr, sr, cp, sp, cy, sy = (f(a) for a in (r, p, w) for f in (math.cos, math.sin))
    return [[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr, x],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr, y],
            [-sp, cp * sr, cp * cr, z], [0, 0, 0, 1]]


def frames(robot: ET.Element) -> dict[str, Matrix]:
    """Where each link is, from "world", with all joints at zero."""
    below: dict[str, list[ET.Element]] = {}
    for joint in robot.findall("joint"):
        below.setdefault(joint.find("parent").get("link"), []).append(joint)
    found = {"world": pose(None)}
    todo = ["world"]
    while todo:
        link = todo.pop()
        for joint in below.get(link, []):
            child = joint.find("child").get("link")
            found[child] = times(found[link], pose(joint.find("origin")))
            todo.append(child)
    return found


def differences(ours: str, xacro: str) -> list[str]:
    """Links, joints, limits, mimic, meshes and frames."""
    def parts(robot: ET.Element) -> dict[tuple[str, str | None], str]:
        found = {}
        for node in robot:
            name = node.get("name", "")
            if name.endswith("_mount_joint"):  # the frames tell whether these two fit
                node.remove(node.find("origin"))
                node.remove(node.find("parent"))
            if not name.endswith(("_flange", "_flange_joint")):
                text = ET.tostring(node, "unicode")
                found[node.tag, name] = ET.canonicalize(text, strip_text=True)
        return found

    a, b = ET.fromstring(ours), ET.fromstring(xacro)
    where, expected = frames(a), frames(b)
    problems = []
    for link in expected.keys() & where.keys():
        far = max(abs(x - y) for p, q in zip(where[link], expected[link]) for x, y in zip(p, q))
        if far > 1e-9:
            problems.append(f"{link} is off by {far}")
    first, second = parts(a), parts(b)
    return problems + [f"{key} differs" for key in first.keys() | second.keys()
                       if first.get(key) != second.get(key)]


def moved(assembly: Assembly, offsets: dict, prefix: str) -> str:
    """What xacro makes of the assembly, with two links between two parts.

    <id>_flange has the turn of the catalog, and <id>_mount_link the offset. So nobody has to
    multiply them here, and the macros get no origin that they could use in another way.
    """
    text = assembly.xacro().replace('name="prefix" default=""', f'name="prefix" default="{prefix}"')
    parent, rpy = "world", "0 0 0"
    for part in assembly.parts:
        head, mark, rest = text.partition(f"<xacro:{part.macro}\n")
        call = mark + rest
        old = f'<parent link="{parent}"/>' if part.root else f'parent="{parent}"'
        origin = f'<origin xyz="0 0 0" rpy="{rpy}"/>'
        assert old in call and origin in call
        name = f"$(arg prefix){part.id}"
        call = call.replace(old, old.replace(parent, f"{name}_mount_link"), 1).replace(
            origin, '<origin xyz="0 0 0" rpy="0 0 0"/>', 1)
        xyz, turn = (" ".join(map(str, offsets[part.id][key])) for key in ("xyz", "rpy"))
        text = f'''{head}<link name="{name}_flange"/><link name="{name}_mount_link"/>
          <joint name="{name}_flange_joint" type="fixed">
            <parent link="{parent}"/><child link="{name}_flange"/>{origin}</joint>
          <joint name="{name}_mount_joint" type="fixed">
            <parent link="{name}_flange"/><child link="{name}_mount_link"/>
            <origin xyz="{xyz}" rpy="{turn}"/></joint>
          {call}'''
        parent, rpy = f"$(arg prefix){part.flange}", part.flange_rpy
    return expand(text)


def check_all(baseline: Path, composed: Path, catalog: Catalog) -> int:
    on_site = {robot["id"] for robot in json.loads((baseline / "data/robots.json").read_text())}
    models = assemblies(Catalog(catalog.brands, [p for p in catalog.parts if p.id in on_site]))
    bad, files, slowest = 0, Counter(), 0.0
    for start in range(0, len(models), 400):
        some = models[start:start + 400]
        for model, made in zip(some, compose(
                composed, [{"ids": [part.id for part in model.parts]} for model in some])):
            if "error" in made:
                print(f"DIFFERENT {model.id}: {made['error']}")
                bad += 1
                continue
            slowest = max(slowest, made["ms"])
            wanted = (baseline / f"data/models/{model.id}.urdf").read_text()
            package = zipfile.ZipFile(baseline / f"data/models/{model.id}_bringup.zip")
            names = {name.split("/", 1)[1] for name in package.namelist()}
            wrong = [name for name in names - {"assembly.json", f"urdf/{model.id}.urdf"}
                     if package.read(f"{model.id}_bringup/{name}").decode() != made["files"][name]]
            if names != made["files"].keys():
                wrong.append("list of files")
            if not same_xml(wanted, made["urdf"]):
                wrong.append("URDF")
            files.update(wrong)
            bad += bool(wrong)
            if wrong and bad < 4:
                print(f"DIFFERENT {model.id}: {wrong}")
    print(f"as on the website: {len(models)} models and packages, {bad} differ {dict(files)}, "
          f"slowest composition {slowest:.1f} ms")
    return bad


def check_moved(composed: Path, catalog: Catalog, count: int) -> int:
    rand = random.Random(105)
    of = {kind: [p for p in catalog.parts if p.type == kind
                 and (composed / f"data/parts/{p.id}.json").is_file()]
          for kind in ("arm", "end_effector", "base")}
    fixed = [("ur3", "robotiq_2f85", "pedestal_small"),
             ("crx10ia_l", "robotiq_2f85", "table_mount"),
             ("gp165r", "robotiq_2f140", None)]
    combined = [[catalog.get(i) for i in ids if i] for ids in fixed]
    while len(combined) < count:
        chosen = (rand.choice(of["arm"]), rand.choice([None, *of["end_effector"]]),
                  rand.choice([None, *of["base"]]))
        combined.append([part for part in chosen if part])
    cases, models = [], []
    for i, parts in enumerate(combined[:count]):
        model = Assembly.of(*parts)
        offsets = {part.id: {"xyz": [round(rand.uniform(-1, 1), 4) for _ in range(3)],
                             "rpy": [round(rand.uniform(-3, 3), 4) for _ in range(3)]}
                   for part in parts}
        if i % 5 == 0:  # straight down, where roll and yaw are the same turn
            offsets[parts[-1].id]["rpy"] = [0.3, math.pi / 2, -0.2]
        prefix = "left_" if i % 2 else ""
        models.append((model, offsets, prefix))
        cases.append({"ids": [p.id for p in model.parts], "offsets": offsets, "prefix": prefix,
                      "zipped": i < 5})
    answers = compose(composed, cases)
    bad = 0
    with ThreadPoolExecutor(4) as pool:
        references = list(pool.map(lambda args: moved(*args), models))
        for (model, _, prefix), made, wanted in zip(models, answers, references):
            problems = ([made["error"]] if "error" in made
                        else differences(made["urdf"], wanted))
            if "zip" in made:
                archive = zipfile.ZipFile(io.BytesIO(base64.b64decode(made["zip"])))
                assert archive.testzip() is None
                for name, text in made["files"].items():
                    assert archive.read(f"robot/{name}").decode() == text, name
            if problems:
                bad += 1
                print(f"DIFFERENT {model.id} with {prefix!r}: {problems[:3]}")
        # The composed xacro file must give the composed URDF.
        again = list(pool.map(lambda made: expand(next(
            text for name, text in made["files"].items() if name.endswith(".xacro"))), answers))
    wrong = sum(not same_xml(text, made["urdf"]) for text, made in zip(again, answers))
    print(f"moved: {len(models)} models with offsets, half of them with a prefix, {bad} differ "
          f"from xacro, {wrong} composed xacro files give another model")
    return bad + wrong


def check_refused(composed: Path) -> int:
    ur3 = {"id": "ur3", "revision": "?", "parent": None, "xyz": [0, 0, 0], "rpy": [0, 0, 0]}
    known = json.loads((composed / "data/parts/ur3.json").read_text())["revision"]
    ur3_now = {**ur3, "revision": known}
    changes = {
        "version": {"version": 2},
        "changed": {"parts": [ur3]},
        "below": {"parts": [{**ur3_now, "parent": {"part": "gp7", "frame": "tool0"}}]},
        "twice": {"parts": [ur3_now, ur3_now]},
        "three numbers": {"parts": [{**ur3_now, "xyz": [0, 0]}]},
        "prefix": {"prefix": '"/>'},
    }
    answers = compose(composed, [{"ids": ["ur3"], "change": change} for change in changes.values()])
    wrong = [word for word, made in zip(changes, answers) if word not in made.get("error", "")]
    print(f"refused: {len(changes) - len(wrong)} of {len(changes)} broken recipes {wrong or ''}")
    return len(wrong)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path)
    parser.add_argument("composed", type=Path)
    parser.add_argument("--moved", type=int, default=80)
    args = parser.parse_args()
    catalog = Catalog.installed()
    return bool(check_all(args.baseline, args.composed, catalog)
                + check_moved(args.composed, catalog, args.moved) + check_refused(args.composed))


if __name__ == "__main__":
    sys.exit(main())
