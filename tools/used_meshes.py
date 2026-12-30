#!/usr/bin/env python3
"""Write used-meshes.txt, the list of the meshes that the web viewer gets a small copy of.

    source install/setup.bash
    rdsa/.venv/bin/python tools/used_meshes.py

These are the visual meshes of all catalog entries. The other ones of a robot package are not
converted and not published, because some have terms of their own. The list is a file, so that
the id of a mesh bundle can be computed without ROS. Run this after a change of the catalog or
of a robot package. tests/smoke_test.py fails if the list is out of date.
"""
from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor

from mesh_files import PACKAGES, REPO, USED, is_converted

sys.path.insert(0, str(REPO / "rdsa"))
from rdsa.assembly import Assembly  # noqa: E402
from rdsa.catalog import Catalog  # noqa: E402
from rdsa.hosted import meshes_of  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=2,
                        help="xacro programs at the same time (default 2: little memory)")
    jobs = parser.parse_args().jobs
    parts = Catalog.installed().parts
    # The workspace can hold robots of the user, or lack some of ours.
    parts = [part for part in parts if part.package in PACKAGES]
    missing = PACKAGES.keys() - {part.package for part in parts}
    if missing:
        print("no robots found of:", *sorted(missing), file=sys.stderr)
        return 1
    # Threads are enough, because xacro is a program of its own.
    with ThreadPoolExecutor(max(jobs, 1)) as pool:
        meshes = pool.map(lambda part: meshes_of(Assembly.of(part).urdf()), parts)
        used = sorted(mesh for mesh in set().union(*meshes) if is_converted(mesh))
    (REPO / USED).write_text("\n".join(used) + "\n", encoding="utf-8")
    print(f"{len(used)} meshes of {len(parts)} catalog entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
