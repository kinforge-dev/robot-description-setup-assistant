#!/usr/bin/env python3
"""Turn a moved URDF bundle into the experimental Webots PROTO and check it in a fresh,
headless Webots R2025a (#262).

    python3 tests/acceptance/check_webots.py BUNDLE --expect FILE --out DIR [--report FILE]

Needs rdsa/ on the Python path with rdsa/requirements.txt and the mesh readers of
rdsa/requirements-sim.txt, and Webots R2025a with xvfb-run; no ROS. From the bundle of the
acceptance assembly (a UR10e with a Robotiq 2F-85 on a 600 mm pedestal, turned 90 degrees):

- a strict export must stop: the gripper's mimic joints are a coupling Webots cannot hold
  (TARGET_FEATURE_UNSUPPORTED through the registry, MIMIC_UNSUPPORTED from the writer);
- the non-strict export, with the loss recorded, is written to DIR/<name>, verified from a
  moved copy at the level ``simulation`` (rdsa.verify.webots_model), and the tool poses Webots
  gives are compared with FILE, worked out without the URDF.

Negative controls, each of which must fail for this to pass:
- the turn of the arm on its pedestal reversed: every name stays, so only the poses can find it;
- a mesh taken out: the files check fails before any success is claimed;
- the Physics of a moving link taken out of the PROTO: INERTIAL_MISSING names the link;
- the tool0 node renamed: LINK_MISSING names it;
- tool0 written as a Solid without Physics between the wrist and the gripper: the gripper is cut
  loose and falls, and LINK_DETACHED names it;
- the bounding object of one link pointed at a copy 1.5 times too large:
  GEOMETRY_SCALE_MISMATCH names it.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

from check_gazebo import POSITION, TURN, by_id, negative
from rdsa.contracts.diagnostics import Check, DiagnosticError, overall
from rdsa.export import webots
from rdsa.export.kinematics import Pose, compare_poses
from rdsa.resolve import read_urdf
from rdsa.targets.builtin import default_registry
from rdsa.targets.simulators import colors_of
from rdsa.verify import webots_model


def export(bundle: Path, urdf: str, out: Path, name: str, strict: bool = False) -> Path:
    webots.write(read_urdf(urdf, name=name), bundle, out / name, name, colors=colors_of(urdf),
                 reference=urdf, strict=strict)
    return out / name


def proto_of(folder: Path) -> Path:
    return next((folder / "protos").glob("*.proto"))


def solid_block(text: str, define: str) -> tuple[int, int]:
    """The span of a Solid of the PROTO, by its DEF, through its closing brace."""
    start = text.index(f"DEF {define} Solid {{")
    depth, i = 0, text.index("{", start)
    while True:
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return start, i + 1
        i += 1


def strict_refusal(urdf: str, bundle: Path, scratch: Path, name: str) -> Check:
    blocked = default_registry().preflight(read_urdf(urdf, name=name), "webots_proto")
    preflight = {(d.code, d.observed) for d in blocked.blocked}
    try:
        export(bundle, urdf, scratch / "strict", name, strict=True)
        writer: set[str] = set()
    except DiagnosticError as error:
        writer = {f"{d.code} {d.entity}" for d in error.diagnostics}
    ok = ("TARGET_FEATURE_UNSUPPORTED", "joint.mimic") in preflight and writer and all(
        w.startswith("MIMIC_UNSUPPORTED") for w in writer)
    return Check(id="negative_mimic_strict", status="pass" if ok else "fail", summary=(
        f"a strict export stops, as it must: the registry gives TARGET_FEATURE_UNSUPPORTED "
        f"joint.mimic, the writer {', '.join(sorted(writer))}" if ok else
        f"a strict export of mimic joints did not stop: {preflight}, {writer}"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--expect", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    options = parser.parse_args()
    expect = json.loads(options.expect.read_text())
    manifest = json.loads((options.bundle / "bundle.json").read_text())
    name, urdf = manifest["name"], (options.bundle / manifest["urdf"]).read_text()
    options.out.mkdir(parents=True, exist_ok=True)
    if any(options.out.iterdir()):
        raise SystemExit(f"{options.out} is not empty")

    checks: list[Check] = []
    with tempfile.TemporaryDirectory(prefix="rdsa-strict-") as scratch:
        checks.append(strict_refusal(urdf, options.bundle, Path(scratch), name))
    made = export(options.bundle, urdf, options.out, name)
    with tempfile.TemporaryDirectory(prefix="rdsa-moved ") as moved_root:
        moved = Path(moved_root) / name
        shutil.copytree(made, moved)
        extra = [{"label": f"expect {case}", "values": values["joints"]}
                 for case, values in expect["cases"].items()]
        report: dict = {}
        checks += webots_model.verify(moved, "simulation", position_m=POSITION, report=report,
                                      extra_vectors=extra)
    result = report.get("result") or {}
    poses = webots_model.pose_function(result) if result else None
    for case, values in expect["cases"].items():
        frames = {f: Pose(tuple(v["xyz"]), tuple(v["quat"])) for f, v in values["frames"].items()}
        got = poses(values["joints"]) if poses else {}
        checks.append(compare_poses(frames, {f: got.get(f) for f in frames},
                                    check_id=f"webots_expected_{case}",
                                    evidence=f"webots at {case}", position_m=POSITION))

    upstream = frozenset({"world", "pedestal_large", "mount_point", "pedestal_large_joint"})
    with tempfile.TemporaryDirectory(prefix="rdsa-wrong-") as scratch:
        scratch_path = Path(scratch)
        wrong_urdf, count = TURN.subn('rpy="0 0 -1.5708"', urdf)
        if count != 1:
            raise SystemExit(f"the turn of the arm is in {count} places of the URDF, not one")
        wrong = export(options.bundle, wrong_urdf, scratch_path / "turn", name)
        (wrong / "reference" / f"{name}.urdf").write_text(urdf)  # judged against the right one
        turned = webots_model.verify(wrong, "kinematics", position_m=POSITION)
        checks.append(negative(by_id(turned, "wb_poses"), {"KINEMATIC_DIVERGENCE"},
                               must_not_name=upstream, label="wrong_turn"))

        def broken(label: str, edit) -> Path:
            folder = export(options.bundle, urdf, scratch_path / label, name)
            edit(folder)
            return folder

        def drop_mesh(folder: Path) -> None:
            sorted((folder / "protos" / "meshes").rglob("*.*"))[0].unlink()

        def drop_physics(folder: Path) -> None:
            path = proto_of(folder)
            text = path.read_text()
            start, end = solid_block(text, "L_forearm_link")
            block = re.sub(r"\n\s*physics Physics \{[^{}]*\}(?=\s*\}\s*$)", "",
                           text[start:end])
            path.write_text(text[:start] + block + text[end:])

        def rename_tool0(folder: Path) -> None:
            path = proto_of(folder)
            path.write_text(path.read_text().replace("DEF L_tool0 ", "DEF L_tool "))

        def solid_tool0(folder: Path) -> None:
            # tool0 as a Solid without Physics between the wrist and the gripper, as the first
            # version of the writer had it: the gripper becomes a body of its own and falls.
            path = proto_of(folder)
            path.write_text(path.read_text().replace(
                "DEF L_tool0 Pose {", 'DEF L_tool0 Solid {\n name "tool0"', 1))

        def wrong_scale(folder: Path) -> None:
            # The bounding object of the link points at a copy 1.5 times too large, as a
            # writer that scaled a copy wrongly would leave it.
            path = proto_of(folder)
            text = path.read_text()
            start, end = solid_block(text, "L_upper_arm_link")
            block = text[start:end]
            url = re.findall(r'boundingObject[^\n]*?url \[ "([^"]+)" \]', block)[-1]
            copy = "meshes/scaled/upper_arm_wrong.stl"
            (path.parent / copy).parent.mkdir(parents=True, exist_ok=True)
            (path.parent / copy).write_bytes(webots.scaled_stl(
                (path.parent / url).read_bytes(), (1.5, 1.5, 1.5)))
            marker = block.rindex(f'url [ "{url}" ]')
            old = f'url [ "{url}" ]'
            block = block[:marker] + f'url [ "{copy}" ]' + block[marker + len(old):]
            path.write_text(text[:start] + block + text[end:])

        files = webots_model.verify(broken("mesh", drop_mesh), "files")
        checks.append(negative(by_id(files, "wb_files"), {"MESH_MISSING"}, label="mesh"))
        inertial = webots_model.verify(broken("inertial", drop_physics), "load")
        checks.append(negative(by_id(inertial, "wb_inventory"), {"INERTIAL_MISSING"},
                               "forearm_link", label="inertial"))
        frame = webots_model.verify(broken("frame", rename_tool0), "load")
        checks.append(negative(by_id(frame, "wb_inventory"), {"LINK_MISSING"}, "tool0",
                               label="frame"))
        detached = webots_model.verify(broken("detached", solid_tool0), "simulation")
        checks.append(negative(by_id(detached, "wb_simulation"), {"LINK_DETACHED"},
                               "robotiq_85_base_link", label="detached"))
        scale = webots_model.verify(broken("scale", wrong_scale), "load")
        checks.append(negative(by_id(scale, "wb_scale"), {"GEOMETRY_SCALE_MISMATCH"},
                               "upper_arm_link", label="scale"))

    status = overall(checks)
    webots_manifest = json.loads((made / "webots.json").read_text())
    out = {
        "bundle": name, "revision": manifest.get("revision"), "status": status,
        "experimental": True,
        "artifact": {"digest": report.get("digest"), "files": sorted(
            p.relative_to(made).as_posix() for p in made.rglob("*") if p.is_file())},
        "version": report.get("version"),
        "inventory": {"links": webots_manifest["links"], "joints": webots_manifest["joints"],
                      "frames": webots_manifest["frames"], "loaded": report.get("inventory")},
        "pose_errors": (report.get("parity") or {}).get("worst"),
        "parity": report.get("parity"),
        "rays": report.get("rays"),
        "simulation": report.get("simulation"),
        "log": report.get("log"),
        "losses": webots_manifest["losses"], "assumptions": webots_manifest["assumptions"],
        "checks": [check.model_dump(mode="json") for check in checks],
    }
    text = json.dumps(out, indent=2) + "\n"
    if options.report:
        options.report.parent.mkdir(parents=True, exist_ok=True)
        options.report.write_text(text)
    for check in checks:
        print(f"{check.status:>8}  {check.id}: {check.summary}")
        for diagnostic in check.diagnostics[:5]:
            print(f"          {diagnostic.code} {diagnostic.entity}: {diagnostic.message}")
    print(f"overall: {status}")
    return 0 if status == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
