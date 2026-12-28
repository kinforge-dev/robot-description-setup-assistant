#!/usr/bin/env python3
"""Check a running app (run.sh) end to end: web page, backend and C++ node.

Every catalog entry must have a URDF that is one tree, the frames to attach other parts
to, meshes the app can serve, and a package to download.

    python3 scripts/smoke_test.py http://127.0.0.1:8000 --wait 60
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
CATALOG = REPO / "robot_description_setup_assistant" / "config" / "catalog"
WORKERS = 4


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read()


def known_broken() -> set[str]:
    """Models whose own repository lists them as not being one tree yet."""
    lists = REPO.glob("deps/*/test/known_invalid_models.txt")
    return {name for path in lists for name in path.read_text().split()}


def roots(urdf: ET.Element) -> list[str]:
    """Links that no joint leads to. A robot has exactly one."""
    children = [j.find("child").get("link") for j in urdf.findall("joint")]
    links = [link.get("name") for link in urdf.findall("link")]
    assert len(children) == len(set(children)), "a link has two parents"
    return [name for name in links if name not in children]


def check_entry(base: str, robot: dict, broken: set[str]) -> tuple[str, set[str]]:
    """Return what is wrong with a catalog entry ("" if nothing) and the meshes it uses."""
    url = f"{base}/api/robots/{robot['id']}"
    try:
        if robot["image_path"]:
            assert get(f"{url}/image"), "empty image"
        result = json.loads(get(f"{url}/urdf"))
        assert not result["error"], result["error"]
        urdf = ET.fromstring(result["urdf_xml"])
        if robot["id"] not in broken:
            assert len(roots(urdf)) == 1, f"not one tree: {roots(urdf)}"
        if robot["type"] == "arm":
            moving = [j for j in urdf.findall("joint") if j.get("type") != "fixed"]
            assert moving, "no moving joints"
        links = {link.get("name") for link in urdf.findall("link")}
        for frame in ("tool_frame", "mount_frame"):
            name = robot["attach"][frame]
            assert not name or name in links, f"{frame} {name} is not a link"
        with zipfile.ZipFile(io.BytesIO(get(f"{url}/package"))) as package:
            for name in package.namelist():
                if name.endswith(".py"):
                    compile(package.read(name), name, "exec")
                elif name.endswith(".xml"):
                    ET.fromstring(package.read(name))
    except (AssertionError, OSError, ValueError, SyntaxError, ET.ParseError) as error:
        return f"{robot['id']}: {error}", set()
    names = {mesh.get("filename") for mesh in urdf.iter("mesh")}
    return "", {name.removeprefix("package://") for name in names}


def check_mesh(base: str, name: str) -> str:
    """Return what is wrong with a mesh. The app refuses very large ones on purpose."""
    try:
        with urllib.request.urlopen(f"{base}/meshes/{name}", timeout=60) as response:
            start = response.read(2)
    except urllib.error.HTTPError as error:
        return "" if error.code == 413 else f"{name}: {error}"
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
                raise SystemExit(f"{base} did not come up within {seconds:.0f} s")
            time.sleep(1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="address of the running app")
    parser.add_argument("--wait", type=float, default=0, help="seconds to wait for it")
    parser.add_argument("--bundle", action="store_true",
                        help="also require a converted mesh for every .dae")
    args = parser.parse_args()
    base = args.base.rstrip("/")
    wait_until_up(base, args.wait)

    page = get(f"{base}/").decode()
    assert '<div id="root">' in page, "the web page is not served"

    expected: set[str] = set()
    for path in CATALOG.rglob("*.yml"):
        expected |= set((yaml.safe_load(path.read_text()) or {}).get("robots") or {})
    robots = json.loads(get(f"{base}/api/robots"))
    served = {robot["id"] for robot in robots}
    assert served == expected, f"catalog differs: {sorted(served ^ expected)[:10]}"
    assert len(robots) == len(served), "two entries have the same id"

    broken = known_broken()
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda robot: check_entry(base, robot, broken), robots))
        meshes = sorted(set().union(*(used for _, used in results)))
        bad = [error for error, _ in results if error]
        bad += [error for error in pool.map(lambda name: check_mesh(base, name), meshes) if error]
        if args.bundle:
            converted = json.loads(get(f"{base}/meshes-opt/manifest.json"))["meshes"]
            used = [name for name in meshes if name.endswith(".dae")]
            bad += [f"{name}: not in the mesh bundle" for name in used if name not in converted]
            web = [converted[name] for name in used if name in converted]
            assert web, "the mesh bundle is empty"
            bad += [e for e in pool.map(lambda name: check_web_mesh(base, name), web) if e]
            print(f"{len(web)} converted meshes checked")
    print("\n".join(bad))
    print(f"{len(robots)} entries and {len(meshes)} meshes checked, {len(bad)} problems")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
