#!/usr/bin/env python3
"""Turn a moved URDF bundle into MuJoCo and USD models and check their poses (#253, #255).

    python3 tests/acceptance/check_simulators.py BUNDLE --expect FILE --out DIR [--report FILE]

Needs rdsa/ on the Python path and rdsa/requirements.txt with rdsa/requirements-sim.txt; no
ROS and no GPU. From the bundle of the acceptance assembly (tests/acceptance/export_packages.py)
it writes DIR/mujoco and DIR/usd, verifies each from a moved copy (rdsa.verify.mujoco_model,
rdsa.verify.usd_stage) and compares their tool poses with FILE, worked out without the URDF.

Negative controls, each of which must fail for this to pass:
- the turn of the arm on its pedestal reversed in a copy of the bundle: every frame name stays,
  so only the poses can find it, against the correct URDF and against FILE;
- one mesh taken out of each export: MuJoCo must refuse to compile, USD must name the layer.

Isaac Sim is not run here (#256): the report says not_run for it, never pass.
"""
from __future__ import annotations

import argparse
import json
import platform
import re
import sys
import tempfile
from importlib import metadata
from pathlib import Path

from rdsa.contracts.diagnostics import Check, overall
from rdsa.export import mjcf, usd
from rdsa.export.kinematics import POSITION_M, Pose, compare_poses
from rdsa.resolve import read_urdf
from rdsa.targets.simulators import colors_of
from rdsa.verify import mujoco_model, usd_stage
from rdsa.verify.poses import compare

TURN = re.compile(r'rpy="0 0 1\.5708"')
# The xacro writes angles with 6 digits (1.5708 for pi / 2): 5 um at the tool, so 1e-5 m.
POSITION = POSITION_M / 10


def version(package: str) -> str | None:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


def export(bundle: Path, urdf: str, out: Path, name: str) -> tuple[Path, Path]:
    model, colors = read_urdf(urdf, name=name), colors_of(urdf)
    mjcf.write(model, bundle, out / "mujoco", name, colors=colors, reference=urdf)
    usd.write(model, bundle, out / "usd", name, colors=colors, reference=urdf)
    return out / "mujoco", out / "usd"


def runtime_poses(mujoco_folder: Path, usd_folder: Path):
    """The pose functions of the two exports, each loaded from its own files."""
    import mujoco
    from pxr import Usd

    model = mujoco.MjModel.from_xml_path(str(mujoco_folder / json.loads(
        (mujoco_folder / "mujoco.json").read_text())["model"]))
    names = json.loads((usd_folder / "names.json").read_text())
    stage = Usd.Stage.Open(str(usd_folder / names["stage"]))
    return {"mujoco": mujoco_model.pose_function(model, mujoco.MjData(model)),
            "usd": usd_stage.joint_poses(stage, names)}


def expected(expect: dict, poses, runtime: str) -> list[Check]:
    checks = []
    for case, values in expect["cases"].items():
        frames = {f: Pose(tuple(v["xyz"]), tuple(v["quat"])) for f, v in values["frames"].items()}
        got = poses(values["joints"])
        checks.append(compare_poses(frames, {f: got.get(f) for f in frames},
                                    check_id=f"{runtime}_expected_{case}",
                                    evidence=f"{runtime} at {case}", position_m=POSITION))
    return checks


def negative(check: Check, expect_codes: set[str], must_not_name: set[str] = frozenset()
             ) -> Check:
    """A negative control passes when the check it wraps fails for the expected reason."""
    codes = {d.code for d in check.diagnostics}
    named = {d.entity for d in check.diagnostics}
    ok = check.status == "fail" and codes & expect_codes and not named & must_not_name
    return Check(id=f"negative_{check.id}", status="pass" if ok else "fail", summary=(
        f"{check.id} {check.status} as it must, naming {', '.join(sorted(named)[:4])}" if ok else
        f"{check.id} was {check.status} ({', '.join(sorted(codes)) or 'no diagnostics'}): a "
        "wrong model would go unnoticed"), diagnostics=() if ok else check.diagnostics[:5])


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
    mujoco_folder, usd_folder = export(options.bundle, urdf, options.out, name)
    mujoco_checks = mujoco_model.verify(mujoco_folder, "simulation", position_m=POSITION)
    usd_checks = usd_stage.verify(usd_folder, "articulation", position_m=POSITION)
    checks += mujoco_checks + usd_checks
    poses = runtime_poses(mujoco_folder, usd_folder)
    for runtime, function in poses.items():
        checks += expected(expect, function, runtime)

    # The arm turned the wrong way on its pedestal: same names, wrong poses.
    wrong_urdf, count = TURN.subn('rpy="0 0 -1.5708"', urdf)
    if count != 1:
        raise SystemExit(f"the turn of the arm is in {count} places of the URDF, not one")
    upstream = {"world", "pedestal_large", "mount_point"}
    with tempfile.TemporaryDirectory(prefix="rdsa-wrong-") as scratch:
        wrong = export(options.bundle, wrong_urdf, Path(scratch), name)
        for runtime, function in runtime_poses(*wrong).items():
            reference, _ = compare(urdf, function, runtime=f"wrong {runtime}",
                                   check_id=f"wrong_turn_{runtime}", position_m=POSITION)
            checks.append(negative(reference, {"FRAME_POSITION_MISMATCH",
                                               "FRAME_ORIENTATION_MISMATCH"}, upstream))
            for check in expected(expect, function, f"wrong_turn_{runtime}"):
                checks.append(negative(check, {"FRAME_POSITION_MISMATCH",
                                               "FRAME_ORIENTATION_MISMATCH"}, upstream))
        # One mesh taken out of each export.
        mesh = next(p for p in sorted((wrong[0] / "assets").rglob("*.stl")))
        mesh.unlink()
        compiled = [c for c in mujoco_model.verify(wrong[0], "compile")
                    if c.id == "mjcf_compile"][0]
        checks.append(negative(compiled, {"MJCF_COMPILE_FAILED"}))
        layer = next(p for p in sorted((wrong[1] / "assets").rglob("*.usdc")))
        layer.unlink()
        checks.append(negative(usd_stage.verify(wrong[1], "stage")[0],
                               {"USD_DEPENDENCY_UNRESOLVED"}))

    checks.append(Check(id="isaac_sim", status="not_run", required=False, summary=(
        "Isaac Sim needs an NVIDIA RTX GPU; it is the verifier of #256. The USD stage was "
        "checked with usd-core only.")))
    status = overall(checks)
    pose_rows = []
    for runtime, function in poses.items():
        _check, rows = compare(urdf, function, runtime=runtime, position_m=POSITION)
        pose_rows += [dict(row, runtime=runtime) for row in rows]
    import mujoco

    mujoco_manifest = json.loads((mujoco_folder / "mujoco.json").read_text())
    model = mujoco.MjModel.from_xml_path(str(mujoco_folder / mujoco_manifest["model"]))
    _check, trace = mujoco_model.simulate(model, mujoco.MjData(model), mujoco_manifest)
    report = {
        "bundle": manifest["name"], "revision": manifest.get("revision"), "status": status,
        "versions": {"python": platform.python_version(), "mujoco": version("mujoco"),
                     "usd-core": version("usd-core"), "trimesh": version("trimesh"),
                     "pycollada": version("pycollada"), "isaac-sim": None},
        "joint_map": {"mujoco": json.loads((mujoco_folder / "mujoco.json").read_text())["joints"],
                      "usd": json.loads((usd_folder / "names.json").read_text())["joints"]},
        "pose_errors": pose_rows,
        "simulation": {"timestep_s": float(model.opt.timestep), "steps": mujoco_model.STEPS,
                       "initial_state": "all joints at zero, at rest", "trace": trace},
        "checks": [check.model_dump(mode="json") for check in checks],
    }
    text = json.dumps(report, indent=2) + "\n"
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
