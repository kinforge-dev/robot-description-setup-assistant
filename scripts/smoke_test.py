#!/usr/bin/env python3
"""Check a running app (run.sh) end to end: web page, backend and C++ node.

    python3 scripts/smoke_test.py http://127.0.0.1:8000 --wait 60
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

CATALOG = (
    Path(__file__).resolve().parent.parent
    / "robot_description_setup_assistant" / "config" / "catalog"
)
# One arm per description package, plus a gripper and a base.
ROBOTS = [
    "irb_120_3_0_6", "m_10ia", "kr_10_r1420", "ar1440", "ur3",
    "robotiq_2f85", "floor_plate",
]


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read()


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
    args = parser.parse_args()
    base = args.base.rstrip("/")
    wait_until_up(base, args.wait)

    page = get(f"{base}/").decode()
    assert '<div id="root">' in page, "the web page is not served"

    expected: set[str] = set()
    for path in CATALOG.rglob("*.yml"):
        expected |= set((yaml.safe_load(path.read_text()) or {}).get("robots") or {})
    served = {r["id"] for r in json.loads(get(f"{base}/api/robots"))}
    assert served == expected, f"catalog differs: {sorted(served ^ expected)[:10]}"
    print(f"catalog: {len(served)} entries")

    for robot in ROBOTS:
        result = json.loads(get(f"{base}/api/robots/{robot}/urdf"))
        urdf = result["urdf_xml"]
        assert "<robot" in urdf and not result["error"], f"{robot}: {result['error']}"
        meshes = re.findall(r'filename="package://([^"]+)"', urdf)
        if meshes:
            assert get(f"{base}/meshes/{meshes[0]}"), f"{robot}: empty mesh"
        print(f"{robot}: URDF ok, {len(meshes)} mesh references")
    return 0


if __name__ == "__main__":
    sys.exit(main())
