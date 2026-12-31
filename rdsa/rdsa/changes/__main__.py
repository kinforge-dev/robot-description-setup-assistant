"""Compare two URDF revisions by mechanics and print the ModelDiff as JSON (#312).

    python3 -m rdsa.changes BEFORE.urdf AFTER.urdf \\
        --pose home:joint_2=-1.2,joint_3=0.8 --frame tool0 --relative-to flange

Neither file is run: no xacro, no ROS. Meshes are read to compare their bytes: a file:// or
package:// address (the latter only with ROS sourced), or a path relative to the URDF. A mesh
that cannot be read is reported as unread, never as unchanged.

Exit status: 0 equivalent, 1 changed, 2 unknown (something could not be compared), 3 bad input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from rdsa.changes.mechanical import Tolerances, compare_urdf
from rdsa.contracts.diagnostics import DiagnosticError

EXIT = {"equivalent": 0, "changed": 1, "unknown": 2}


def mesh_digests(urdf: str, folder: Path) -> dict[str, str | None]:
    """sha256 of each mesh the URDF names, read now; None where it cannot be found."""
    from rdsa.assembly.meshes import _local_file

    found: dict[str, str | None] = {}
    for mesh in ET.fromstring(urdf).iter("mesh"):
        uri = mesh.get("filename") or ""
        if uri in found:
            continue
        try:
            file = _local_file(uri) if "://" in uri else (folder / uri)
        except Exception:  # a package index that is not there: unread
            file = None
        found[uri] = hashlib.sha256(Path(file).read_bytes()).hexdigest() \
            if file is not None and Path(file).is_file() else None
    return found


def _pairs(text: str) -> dict[str, float]:
    values = {}
    for item in filter(None, text.split(",")):
        key, _, value = item.partition("=")
        values[key.strip()] = float(value)
    return values


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m rdsa.changes", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--rename", action="append", default=[], metavar="OLD=NEW",
                        help="A link, joint or frame of BEFORE that AFTER calls NEW")
    parser.add_argument("--pose", action="append", default=[], metavar="NAME:J=V,...",
                        help="A named joint vector, rad or m; joints not given are at zero")
    parser.add_argument("--frame", action="append", default=None,
                        help="A frame or link whose pose to compare")
    parser.add_argument("--relative-to", default=None, help="Also compare relative to this")
    parser.add_argument("--position-m", type=float, default=None)
    parser.add_argument("--angle-rad", type=float, default=None)
    args = parser.parse_args(argv)
    try:
        before, after = args.before.read_text(), args.after.read_text()
        rename = dict(item.split("=", 1) for item in args.rename)
        poses = {}
        for item in args.pose:
            name, _, values = item.partition(":")
            poses[name] = _pairs(values)
        tolerances = Tolerances(**{k: v for k, v in (("position_m", args.position_m),
                                                     ("angle_rad", args.angle_rad))
                                   if v is not None})
        diff = compare_urdf(before, after,
                            before_digests=mesh_digests(before, args.before.parent),
                            after_digests=mesh_digests(after, args.after.parent),
                            rename=rename, configurations=poses or None, frames=args.frame,
                            relative_to=args.relative_to, tolerances=tolerances)
    except DiagnosticError as error:
        print(json.dumps({"diagnostics": [d.model_dump(mode="json")
                                          for d in error.diagnostics]}, indent=2))
        return 3
    except (OSError, ValueError, ET.ParseError) as error:
        print(json.dumps({"diagnostics": [{"code": "ARGUMENT_INVALID", "message": str(error)}]},
                         indent=2))
        return 3
    print(json.dumps(diff.model_dump(mode="json", by_alias=True), indent=2))
    return EXIT[diff.status]


if __name__ == "__main__":
    sys.exit(main())
