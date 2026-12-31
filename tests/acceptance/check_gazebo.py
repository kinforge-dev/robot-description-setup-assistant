#!/usr/bin/env python3
"""Turn a moved URDF bundle into a Gazebo model directory and check it in a fresh, headless
Gazebo Harmonic world (#254).

    python3 tests/acceptance/check_gazebo.py BUNDLE --expect FILE --out DIR [--report FILE]

Needs rdsa/ on the Python path with rdsa/requirements.txt and the mesh readers of
rdsa/requirements-sim.txt, and Gazebo Harmonic with its Python bindings (python3-gz-sim8,
python3-sdformat14, libgz-physics7-dartsim); no ROS. From the bundle of the acceptance assembly
(tests/acceptance/export_packages.py: a UR10e with a Robotiq 2F-85 on a 600 mm pedestal, turned
90 degrees) it writes DIR/<name>, verifies it from a moved copy at the level ``simulation``
(rdsa.verify.gazebo_model) and compares the tool poses Gazebo gives with FILE, worked out
without the URDF.

Negative controls, each of which must fail for this to pass:
- the turn of the arm on its pedestal reversed: every name stays, so only the poses can find it;
- a mesh taken out: the files check fails before any success is claimed;
- the inertial of a moving link taken out of model.sdf: INERTIAL_MISSING names the link;
- the tool0 frame taken out of model.sdf: FRAME_MISSING names it;
- the scale of the collision meshes of one link turned to 1: GEOMETRY_SCALE_MISMATCH names it.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

from rdsa.contracts.diagnostics import Check, overall
from rdsa.export import sdf
from rdsa.export.kinematics import POSITION_M, Pose, compare_poses
from rdsa.resolve import read_urdf
from rdsa.targets.simulators import colors_of
from rdsa.verify import gazebo_model

TURN = re.compile(r'rpy="0 0 1\.5708"')
POSITION = POSITION_M / 10  # the xacro writes 1.5708 for pi / 2: 5 um at the tool


def export(bundle: Path, urdf: str, out: Path, name: str) -> Path:
    sdf.write(read_urdf(urdf, name=name), bundle, out / name, name, colors=colors_of(urdf),
              reference=urdf)
    return out / name


def negative(check: Check | None, codes: set[str], entity: str | None = None,
             must_not_name: frozenset[str] = frozenset(), label: str = "") -> Check:
    """Passes when the check it wraps fails for the expected reason, on the expected entity."""
    if check is None:
        return Check(id=f"negative_{label}", status="fail", summary="the check did not run")
    found = {(d.code, d.entity) for d in check.diagnostics}
    named = {e for _c, e in found}
    ok = (check.status == "fail" and any(c in codes and (entity is None or e == entity)
                                         for c, e in found) and not named & must_not_name)
    named_codes = ", ".join(sorted(f"{c} {e}" for c, e in found))[:300]
    only_codes = ", ".join(sorted(c for c, _ in found)) or "no diagnostics"
    summary = (f"{check.id} {check.status} as it must: {named_codes}" if ok else
               f"{check.id} was {check.status} ({only_codes}): a wrong model would go unnoticed")
    return Check(id=f"negative_{label or check.id}", status="pass" if ok else "fail",
                 summary=summary, diagnostics=() if ok else check.diagnostics[:5])


def by_id(checks: list[Check], check_id: str) -> Check | None:
    return next((c for c in checks if c.id == check_id), None)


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

    made = export(options.bundle, urdf, options.out, name)
    # Moved once more, away from the bundle and from where it was written.
    with tempfile.TemporaryDirectory(prefix="rdsa-moved ") as moved_root:
        moved = Path(moved_root) / name
        shutil.copytree(made, moved)
        extra = [{"label": f"expect {case}", "values": values["joints"]}
                 for case, values in expect["cases"].items()]
        report: dict = {}
        checks = gazebo_model.verify(moved, "simulation", position_m=POSITION, report=report,
                                     extra_vectors=extra)
    result = report.get("result") or {}
    poses = gazebo_model.pose_function(result) if result else None
    for case, values in expect["cases"].items():
        frames = {f: Pose(tuple(v["xyz"]), tuple(v["quat"])) for f, v in values["frames"].items()}
        got = poses(values["joints"]) if poses else {}
        checks.append(compare_poses(frames, {f: got.get(f) for f in frames},
                                    check_id=f"gazebo_expected_{case}",
                                    evidence=f"gazebo at {case}", position_m=POSITION))

    upstream = frozenset({"world", "pedestal_large", "mount_point", "pedestal_large_joint"})
    with tempfile.TemporaryDirectory(prefix="rdsa-wrong-") as scratch:
        scratch_path = Path(scratch)
        wrong_urdf, count = TURN.subn('rpy="0 0 -1.5708"', urdf)
        if count != 1:
            raise SystemExit(f"the turn of the arm is in {count} places of the URDF, not one")
        wrong = export(options.bundle, wrong_urdf, scratch_path / "turn", name)
        (wrong / "reference" / f"{name}.urdf").write_text(urdf)  # judged against the right one
        turned = gazebo_model.verify(wrong, "kinematics", position_m=POSITION)
        checks.append(negative(by_id(turned, "gz_poses"), {"KINEMATIC_DIVERGENCE"},
                               must_not_name=upstream, label="wrong_turn"))

        def broken(label: str, edit) -> Path:
            folder = export(options.bundle, urdf, scratch_path / label, name)
            edit(folder)
            return folder

        def drop_mesh(folder: Path) -> None:
            sorted((folder / "meshes").rglob("*.*"))[0].unlink()

        def drop_inertial(folder: Path) -> None:
            text = (folder / "model.sdf").read_text()
            (folder / "model.sdf").write_text(re.sub(
                r'(<link name="forearm_link">.*?)<inertial>.*?</inertial>', r"\1", text,
                count=1, flags=re.S))

        def drop_frame(folder: Path) -> None:
            text = (folder / "model.sdf").read_text()
            (folder / "model.sdf").write_text(re.sub(
                r'<frame name="tool0".*?</frame>', "", text, count=1, flags=re.S).replace(
                'relative_to="tool0"', 'relative_to="flange"'))

        def wrong_scale(folder: Path) -> None:
            text = (folder / "model.sdf").read_text()
            link = re.search(r'<link name="upper_arm_link">.*?</link>', text, flags=re.S)
            assert link is not None
            body = re.sub(r"<collision (.*?)</collision>", lambda m: m.group(0).replace(
                "<mesh>", "<mesh><scale>1.5 1.5 1.5</scale>", 1), link.group(0), flags=re.S)
            (folder / "model.sdf").write_text(text.replace(link.group(0), body))

        files = gazebo_model.verify(broken("mesh", drop_mesh), "files")
        checks.append(negative(by_id(files, "sdf_files"), {"MESH_MISSING"}, label="mesh"))
        inertial = gazebo_model.verify(broken("inertial", drop_inertial), "load")
        checks.append(negative(by_id(inertial, "gz_inventory"), {"INERTIAL_MISSING"},
                               "forearm_link", label="inertial"))
        frame = gazebo_model.verify(broken("frame", drop_frame), "load")
        checks.append(negative(by_id(frame, "gz_inventory"), {"FRAME_MISSING"}, "tool0",
                               label="frame"))
        scale = gazebo_model.verify(broken("scale", wrong_scale), "load")
        checks.append(negative(by_id(scale, "gz_scale"), {"GEOMETRY_SCALE_MISMATCH"},
                               "upper_arm_link", label="scale"))

    status = overall(checks)
    gazebo_manifest = json.loads((made / "gazebo.json").read_text())
    out = {
        "bundle": name, "revision": manifest.get("revision"), "status": status,
        "artifact": {"digest": report.get("digest"), "files": sorted(
            p.relative_to(made).as_posix() for p in made.rglob("*") if p.is_file())},
        "versions": report.get("versions"),
        "inventory": {"links": gazebo_manifest["links"], "joints": gazebo_manifest["joints"],
                      "frames": gazebo_manifest["frames"], "loaded": report.get("inventory")},
        "pose_errors": (report.get("parity") or {}).get("worst"),
        "parity": report.get("parity"),
        "bounding_boxes": report.get("boxes"),
        "simulation": report.get("simulation"),
        "log": report.get("log"),
        "losses": gazebo_manifest["losses"], "assumptions": gazebo_manifest["assumptions"],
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
