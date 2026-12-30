#!/usr/bin/env python3
"""Check a running app (run.sh) end to end.

Every catalog entry must have a picture, a URDF that is one tree, meshes that the app can
serve, and a package to download that holds the same robot. Every gripper and base must go
together with an arm of every brand.

    python3 tests/smoke_test.py http://127.0.0.1:8000 --wait 60
"""
from __future__ import annotations

import argparse
import io
import itertools
import json
import math
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
USED = REPO / "tools" / "used-meshes.txt"
FILES = [REPO / "rdsa_parts" / "catalog.yaml", *sorted(REPO.glob("vendor/*/catalog.yaml"))]
WORKERS = 4


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read()


def check_tree(urdf: ET.Element) -> None:
    """Fail unless all links hang together in one tree that starts at "world".

    On purpose not the check of the app itself, because this one tests it.
    """
    links = [link.get("name") for link in urdf.findall("link")]
    joints = [joint.get("name") for joint in urdf.findall("joint")]
    assert len(links) == len(set(links)), "two links have the same name"
    assert len(joints) == len(set(joints)), "two joints have the same name"
    children: dict[str, list[str]] = {name: [] for name in links}
    for joint in urdf.findall("joint"):
        parent, child = joint.find("parent").get("link"), joint.find("child").get("link")
        assert {parent, child} <= set(links), f"{joint.get('name')} joins a link that is missing"
        children[parent].append(child)
    # In a tree, each link is reached exactly once.
    assert "world" in links, "no link is called world"
    order = ["world"]
    for link in order:
        order += children[link]
        assert len(order) <= len(links), "a link is reached twice"
    assert len(order) == len(links), f"not connected: {sorted(set(links) - set(order))}"


def model(url: str) -> ET.Element:
    """The URDF at this address. Fails unless it is one tree that starts at "world"."""
    result = json.loads(get(url))
    assert not result["error"], result["error"]
    urdf = ET.fromstring(result["urdf_xml"])
    check_tree(urdf)
    return urdf


def check_entry(base: str, robot: dict) -> tuple[str, set[str]]:
    """Return what is wrong with a catalog entry ("" if nothing) and the meshes it uses."""
    url = f"{base}/api/robots/{robot['id']}"
    try:
        assert get(f"{url}/image"), "empty image"
        urdf = model(f"{url}/urdf")
        moving = [j for j in urdf.findall("joint")
                  if j.get("type") != "fixed" and j.find("mimic") is None]
        axes = robot["specifications"]["degrees_of_freedom"]
        assert robot["type"] != "arm" or len(moving) == axes, f"{len(moving)} joints, not {axes}"
        with zipfile.ZipFile(io.BytesIO(get(f"{url}/package"))) as package:
            for name in package.namelist():
                if name.endswith(".py"):
                    compile(package.read(name), name, "exec")
                elif name.endswith((".xml", ".xacro")):
                    ET.fromstring(package.read(name))
    except (AssertionError, OSError, ValueError, SyntaxError, ET.ParseError) as error:
        return f"{robot['id']}: {error}", set()
    names = {mesh.get("filename") for mesh in urdf.iter("mesh")}
    return "", {name.removeprefix("package://") for name in names}


def check_assembly(base: str, arm: str, gripper: str, stand: str) -> str:
    """Return what is wrong with an assembly, or with the package of it."""
    query = f"arm={arm}&end_effector={gripper}&base={stand}"
    try:
        urdf = model(f"{base}/api/assembly/urdf?{query}")
        parents = {j.find("child").get("link"): j.find("parent").get("link")
                   for j in urdf.findall("joint")}
        carriers = set(parents.values())
        # The gripper is on tool0, or on fanuc_flange of the arms by FANUC.
        assert "mount_point" in carriers and carriers & {"tool0", "fanuc_flange"}, (
            "the parts are not joined")
        if not shutil.which("xacro"):
            return ""  # outside of a ROS workspace, as when the Docker image is tested
        with (zipfile.ZipFile(io.BytesIO(get(f"{base}/api/assembly/package?{query}"))) as package,
              tempfile.NamedTemporaryFile(suffix=".xacro") as file):
            name = next(n for n in package.namelist() if n.endswith(".urdf.xacro"))
            file.write(package.read(name))
            file.flush()
            packed = subprocess.run(["xacro", file.name], capture_output=True, text=True,
                                    check=False)
        assert not packed.returncode, packed.stderr
        same = [[ET.tostring(e) for e in root] for root in (urdf, ET.fromstring(packed.stdout))]
        assert same[0] == same[1], "the package holds another robot than the 3D view shows"
    except (AssertionError, OSError, ValueError, ET.ParseError) as error:
        return f"{query}: {error}"
    return ""


def turned(matrix: list[list[float]], joint: ET.Element) -> list[list[float]]:
    """The rotation of the child link, from that of the parent link."""
    origin = joint.find("origin")
    text = origin.get("rpy") if origin is not None else None
    (cr, sr), (cp, sp), (cy, sy) = ((math.cos(float(angle)), math.sin(float(angle)))
                                    for angle in (text or "0 0 0").split())
    own = [[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
           [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
           [-sp, cp * sr, cp * cr]]
    return [[sum(row[k] * own[k][c] for k in range(3)) for c in range(3)] for row in matrix]


def direction(urdf: ET.Element, arm: set[str]) -> list[float]:
    """The z axis of the first link with a shape that does not belong to the arm."""
    rotation = {"world": [[1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]]}
    shapes = {link.get("name") for link in urdf.findall("link") if link.find("visual") is not None}
    order = ["world"]
    for link in order:
        if link in shapes - arm:
            return [row[2] for row in rotation[link]]
        for joint in urdf.findall("joint"):
            if joint.find("parent").get("link") == link:
                child = joint.find("child").get("link")
                rotation[child] = turned(rotation[link], joint)
                order.append(child)
    raise AssertionError("the gripper has no shape")


def check_directions(base: str, arm: str, grippers: list[str]) -> str:
    """Return what is wrong if the grippers point in different ways on this arm."""
    try:
        url = f"{base}/api/assembly/urdf?arm={arm}"
        links = {link.get("name") for link in model(url).findall("link")}
        found = {gripper: direction(model(f"{url}&end_effector={gripper}"), links)
                 for gripper in grippers}
        first = next(iter(found.values()))
        assert all(math.dist(first, other) < 1e-3 for other in found.values()), (
            f"the grippers point in different directions: {found}")
    except (AssertionError, OSError, ValueError, ET.ParseError) as error:
        return f"{arm}: {error}"
    return ""


def check_mesh(base: str, name: str) -> str:
    """Return what is wrong with a mesh."""
    try:
        with urllib.request.urlopen(f"{base}/meshes/{name}", timeout=60) as response:
            start = response.read(2)
    except OSError as error:
        return f"{name}: {error}"
    if start == b"\x1f\x8b":
        return f"{name}: still gzip-compressed"
    return "" if start else f"{name}: empty"


def check_web_mesh(base: str, name: str) -> str:
    """Return what is wrong with a converted mesh of the bundle."""
    try:
        data = get(f"{base}/meshes-opt/{name}")
    except OSError as error:
        return f"{name}: {error}"
    return "" if data[:4] == b"glTF" else f"{name}: not a .glb file"


def wait_until_up(base: str, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            get(f"{base}/api/health")
            return
        except (urllib.error.URLError, OSError):
            if time.monotonic() > deadline:
                raise SystemExit(f"{base} did not come up within {seconds:.0f} s") from None
            time.sleep(1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="address of the running app")
    parser.add_argument("--wait", type=float, default=0, help="seconds to wait for it")
    parser.add_argument("--bundle", action="store_true",
                        help="also require a converted mesh for every visual mesh")
    args = parser.parse_args()
    import yaml  # here, so that the tests of this file do not need it

    base = args.base.rstrip("/")
    wait_until_up(base, args.wait)

    page = get(f"{base}/").decode()
    assert '<div id="root">' in page, "the web page is not served"

    listed = {part: values for path in FILES for brand in yaml.safe_load(path.read_text())[
        "brands"].values() for part, values in brand["parts"].items()}
    expected = set(listed)
    robots = json.loads(get(f"{base}/api/robots"))
    served = {robot["id"] for robot in robots}
    assert served == expected, f"catalog differs: {sorted(served ^ expected)[:10]}"
    assert len(robots) == len(served), "two entries have the same id"

    kinds = {kind: [r["id"] for r in robots if r["type"] == kind]
             for kind in ("arm", "end_effector", "base")}
    one_of_each_brand = list({r["category"]: r["id"] for r in robots if r["type"] == "arm"}
                             .values())
    assemblies = list(itertools.product(one_of_each_brand, kinds["end_effector"], kinds["base"]))

    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda robot: check_entry(base, robot), robots))
        meshes = sorted(set().union(*(used for _, used in results)))
        bad = [error for error, _ in results if error]
        bad += [error for error in pool.map(lambda name: check_mesh(base, name), meshes) if error]
        bad += [e for e in pool.map(lambda ids: check_assembly(base, *ids), assemblies) if e]
        # The macro of a gripper can use a turned flange in another way than others do.
        sideways = [arm for arm in kinds["arm"] if "flange_rpy" in listed[arm]]
        bad += [e for arm in {*one_of_each_brand, *sideways}
                if (e := check_directions(base, arm, kinds["end_effector"]))]
        used = {name for name in meshes if name.endswith(".dae") or "/visual/" in name}
        listed_meshes = set(USED.read_text().split())
        bad += [f"{name}: {USED.name} is out of date, run tools/used_meshes.py"
                for name in sorted(used ^ listed_meshes)]
        if args.bundle:
            converted = json.loads(get(f"{base}/meshes-opt/manifest.json"))["meshes"]
            bad += [f"{name}: not in the mesh bundle" for name in sorted(used - converted.keys())]
            # We publish the bundle, and not every mesh of a robot package may be.
            bad += [f"{name}: in the mesh bundle, but no catalog entry uses it"
                    for name in sorted(converted.keys() - used)]
            web = [converted[name] for name in sorted(used) if name in converted]
            assert web, "the mesh bundle is empty"
            bad += [e for e in pool.map(lambda name: check_web_mesh(base, name), web) if e]
            print(f"{len(web)} converted meshes checked")
    print("\n".join(bad))
    print(f"{len(robots)} entries, {len(meshes)} meshes and {len(assemblies)} assemblies checked, "
          f"{len(bad)} problems")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
