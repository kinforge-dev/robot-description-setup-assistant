"""rdsa-offline: prepare a bundle on a connected machine, check and install it on another.

    python -m rdsa.offline prepare NEW_FOLDER --allow-network --repos dependencies.repos
    python -m rdsa.offline preflight BUNDLE [--repos dependencies.repos] [--json]
    python -m rdsa.offline install BUNDLE --home ~/.rdsa-offline
    python -m rdsa.offline rollback --home ~/.rdsa-offline

Exit codes: 0 done or PASS, 1 preflight not PASS, 2 refused or wrong arguments.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from rdsa.offline.bundle import BundleError, available_docker, install, preflight, prepare, rollback


def arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="rdsa-offline", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("prepare", help="on a connected machine: write a new bundle")
    make.add_argument("out", type=Path)
    make.add_argument("--repos", type=Path, action="append", default=[], required=True,
                      help="a dependencies.repos whose pins the bundle must hold")
    make.add_argument("--allow-network", action="store_true",
                      help="permission to download the pinned sources; required")
    make.add_argument("--profile", choices=("native", "container"), default="native")
    make.add_argument("--ros-distro", default="jazzy")
    make.add_argument("--wheels", type=Path, help="a folder of pip wheels to carry")
    make.add_argument("--image", action="append", default=[],
                      help="a container image to save by its id (container profile)")
    make.add_argument("--tool", action="append", default=None,
                      help="a program the disconnected side must have (default colcon, rosdep)")
    make.add_argument("--exclude", action="append", default=[],
                      help="leave out files matching this pattern, such as sources/*/meshes/x/*")
    check = sub.add_parser("preflight", help="read a bundle and say what is missing")
    check.add_argument("bundle", type=Path)
    check.add_argument("--repos", type=Path, action="append", default=[])
    check.add_argument("--json", action="store_true")
    put = sub.add_parser("install", help="check a bundle, copy it in and make it current")
    put.add_argument("bundle", type=Path)
    put.add_argument("--home", type=Path, required=True)
    put.add_argument("--repos", type=Path, action="append", default=[])
    back = sub.add_parser("rollback", help="make the previous bundle current again")
    back.add_argument("--home", type=Path, required=True)
    return parser.parse_args(argv)


def _show(report) -> None:
    for item in report.items:
        print(f"{item.status:>8}  {item.kind} {item.name}"
              + (f": {item.reason}" if item.reason else ""))
        if item.status != "PASS" and item.supply:
            print(f"          supply: {item.supply}")
    print(f"preflight {report.bundle}: {report.status}")


def main(argv: Sequence[str] | None = None) -> int:
    options = arguments(argv)
    try:
        repos = [p.read_text(encoding="utf-8") for p in getattr(options, "repos", [])]
    except OSError as error:
        print(f"rdsa-offline: {error}", file=sys.stderr)
        return 2
    try:
        if options.command == "prepare":
            from rdsa.offline.bundle import docker_cli

            manifest = prepare(options.out, options.repos, allow_acquisition=options.allow_network,
                               profile=options.profile, ros_distro=options.ros_distro,
                               wheels=options.wheels, images=options.image,
                               exclude=options.exclude,
                               tools=options.tool or ("colcon", "rosdep"),
                               docker=docker_cli if options.image else None)
            print(f"{manifest.id}: {len(manifest.sources)} sources, {len(manifest.files)} files "
                  f"in {options.out}")
            return 0
        if options.command == "preflight":
            report = preflight(options.bundle.resolve(), repos=repos, docker=available_docker())
            if options.json:
                print(json.dumps(report.to_json(), indent=2))
            else:
                _show(report)
            return 0 if report.status == "PASS" else 1
        if options.command == "install":
            target, report = install(options.bundle.resolve(), options.home.resolve(),
                                     repos=repos)
            _show(report)
            print(f"current: {target}")
            return 0 if report.status == "PASS" else 1
        print(f"current: {rollback(options.home.resolve())}")
        return 0
    except BundleError as error:
        print(f"rdsa-offline: {error.problem['code']}: {error.problem['message']}\n"
              f"  {error.problem['next_action']}", file=sys.stderr)
        return 2


def run() -> None:  # the console script
    sys.exit(main())


if __name__ == "__main__":
    sys.exit(main())
