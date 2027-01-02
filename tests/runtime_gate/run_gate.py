#!/usr/bin/env python3
"""Run the paired-runtime gate (#316) on an authored fixture, with or without a planted fault.

    python3 tests/runtime_gate/run_gate.py OUT --fixture demo_cell|analytic_arm
        [--fault NAME] [--without tf|mujoco|gazebo] [--with gazebo] [--history DIR]
        [--label TEXT] [--build]

OUT must not exist. The steps:

1. Write the fixture's raw inputs (tools/demo_robot.py, or the closed-form arm below): a DH
   table, jaw parameters, box meshes and their mass properties. No robot XML.
2. Author it in process through the same MCP tools as #300 (rdsa.api.Client): draft,
   generate, bind meshes and masses, finalize, resolve. A *source* fault is an edit of the
   draft here, so both exporters read the same mistake.
3. Export ros2_description and mjcf. An *adapter* fault changes one export only afterwards.
4. Jazzy: rdsa/rdsa/verify/tf_capture.py builds the package in a fresh workspace with
   colcon --parallel-workers 1 and reads TF at every vector of the oracle (needs a sourced
   ROS 2). MuJoCo: rdsa.verify.mujoco_observe loads the MJCF from a fresh folder.
5. Compare both with the frozen oracle (tests/runtime_gate/oracles/<fixture>.json) and write
   OUT/gate.json; with --history, also add it to the history there.
6. Write the engineering handover of the workflow (#475) to OUT/handover: the approvals, the
   two artifacts and their producers, the static reports of verify_artifact (generated, and
   compile for the MJCF; with --build also the ROS build level), a physical audit of the masses
   for MuJoCo, the gate, the stages and every
   finding with its sample and tolerance. Inputs are redacted: the bundle names no path here.

Exits 0 when the gate passes, 1 when it fails, 2 when a required runtime did not run. --without
withholds one runtime on purpose, to show that the gate is then not_run.

--with gazebo (#495) also exports the sdf target and runs it in Gazebo Harmonic
(rdsa.verify.gazebo_observe) against the same oracle, as a third required runtime: a Gazebo
failure fails the gate, and without Gazebo the gate is not_run, never a pass. --without gazebo
asks for it and withholds it. Without either, Gazebo is not part of the gate.
tests/runtime_gate/gazebo_matrix.py runs the failure modes with it.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "rdsa"), str(ROOT / "tools")]

import demo_robot  # noqa: E402

ZERO = {"translation_m": [0.0, 0.0, 0.0], "rpy_rad": [0.0, 0.0, 0.0]}

# Faults: (where, what). "source" edits the draft before export; "mjcf" or "tf" changes that
# one export after it was written.
FAULTS: dict[str, tuple[str, list[dict[str, Any]] | str]] = {
    "wrong_yaw": ("source", [{"op": "set", "path": "demo_jaws/joints/adapter_joint/origin",
                              "value": {"translation_m": [0.0, 0.0, 0.02],
                                        "rpy_rad": [0.0, 0.0, math.pi / 2]}}]),
    "missing_mimic": ("source", [{"op": "set", "value": None,
                                  "path": "demo_jaws/joints/finger_right_joint/coupling"}]),
    "adapter_shift_15mm": ("source", [{
        "op": "set", "path": "demo_jaws/joints/adapter_joint/origin",
        "value": {"translation_m": [0.0, 0.0, 0.035], "rpy_rad": [0.0, 0.0, 0.0]}}]),
    # The opening direction of the second finger reversed: its coupling still says "follow
    # the first", so every exporter writes the same mistake and only the oracle sees it.
    "gripper_sign_reversed": ("source", [{"op": "set", "value": [0.0, 1.0, 0.0],
                                          "path": "demo_jaws/joints/finger_right_joint/axis"}]),
    "mjcf_axis_reversed": ("mjcf", "demo_arm_j2"),
    "analytic_mjcf_axis_reversed": ("mjcf", "analytic_arm_j2"),
    "sdf_axis_reversed": ("sdf", "demo_arm_j2"),  # with --with gazebo (#495)
}

ANALYTIC_PIECES = [  # (link, file, box size m, centre in the link frame)
    ("base_link", "arm/meshes/base.stl", (0.16, 0.16, 0.08), (0, 0, 0.04)),
    ("link_1", "arm/meshes/link_1.stl", (0.1, 0.25, 0.1), (0, -0.125, 0)),
    ("link_2", "arm/meshes/link_2.stl", (0.3, 0.08, 0.08), (-0.15, 0, 0)),
    ("link_3", "arm/meshes/link_3.stl", (0.2, 0.06, 0.06), (-0.1, 0, 0)),
]


def write_analytic(folder: Path) -> None:
    """The closed-form arm of oracles.py as raw inputs: its DH table and four boxes (CC0-1.0)."""
    sys.path.insert(0, str(HERE))
    from oracles import ANALYTIC_DH

    (folder / "arm" / "meshes").mkdir(parents=True)
    (folder / "arm" / "dh.csv").write_text(ANALYTIC_DH)
    masses = {}
    for link, path, size, centre in ANALYTIC_PIECES:
        (folder / path).write_bytes(demo_robot.stl(demo_robot.corners(size, centre), 1000.0))
        masses[f"analytic_arm/{link}"] = demo_robot.box_inertial(size, centre)
    (folder / "masses.json").write_text(json.dumps(masses, indent=1) + "\n")
    (folder / "LICENSE").write_text("CC0-1.0\n")


def pieces(fixture: str, source: Path) -> list[tuple[str, str, str, str, dict[str, Any]]]:
    """(component, link, path in its folder, unit, inertial) of every piece."""
    if fixture == "analytic_arm":
        masses = json.loads((source / "masses.json").read_text())
        return [("analytic_arm", link, path.removeprefix("arm/"), "mm",
                 masses[f"analytic_arm/{link}"]) for link, path, _s, _c in ANALYTIC_PIECES]
    import yaml

    masses = yaml.safe_load((source / "masses.yaml").read_text())
    return [(component, link, path.split("/", 1)[1], unit, masses[f"{component}/{link}"])
            for component, link, path, unit, _size, _centre in demo_robot.PIECES]


def must(answer: dict[str, Any], status: str = "ok") -> dict[str, Any]:
    if answer.get("status") != status:
        raise SystemExit(f"expected {status}: {json.dumps(answer)[:2000]}")
    return answer


def author(fixture: str, source: Path, work: Path, edits: list[dict[str, Any]],
           targets: tuple[str, ...] = ("ros2_description", "mjcf")) -> dict[str, Any]:
    """Steps 2 and 3: the exported ros2_description and mjcf folders and the model revision."""
    from rdsa.api import Client

    client = Client([ROOT / "rdsa_parts" / "catalog.yaml"], source, work)

    def call(name: str, arguments: dict[str, Any], status: str = "ok") -> dict[str, Any]:
        return must(client.call(name, arguments).model_dump(mode="json"), status)

    arm = "analytic_arm" if fixture == "analytic_arm" else "demo_arm"
    call("create_draft", {"project": "gate", "id": fixture, "title": fixture})
    revision = call("draft_generate", {
        "project": "gate", "expected_revision": 1, "id": arm, "generator": "dh_table",
        "file": "arm/dh.csv", "base": ZERO})["result"]["revision"]
    components = [(arm, "arm")]
    if fixture == "demo_cell":
        revision = call("draft_generate", {
            "project": "gate", "expected_revision": revision, "id": "demo_jaws",
            "generator": "parallel_jaws", "file": "gripper/jaws.yaml"})["result"]["revision"]
        components.append(("demo_jaws", "gripper"))
    bind = []
    for component, link, path, unit, inertial in pieces(fixture, source):
        bind.append({"op": "set", "path": f"{component}/links/{link}/geometry", "value": [{
            "id": "body", "role": "both", "shape": "mesh", "mesh": {"path": path, "unit": unit},
            "origin": ZERO}]})
        bind.append({"op": "set", "path": f"{component}/links/{link}/inertial",
                     "value": inertial})
    revision = call("edit_draft", {"project": "gate", "expected_revision": revision,
                                   "edits": bind})["result"]["revision"]
    if edits:
        revision = call("edit_draft", {"project": "gate", "expected_revision": revision,
                                       "edits": edits})["result"]["revision"]
    handles = {component: call("finalize_draft", {
        "project": "gate", "component": component, "folder": folder})["result"]["handle"]
        for component, folder in components}
    instances = [{"id": "arm", "source": {"kind": "local", "handle": handles[arm]},
                  "transform": ZERO}]
    if fixture == "demo_cell":
        instances.append({"id": "gripper",
                          "source": {"kind": "local", "handle": handles["demo_jaws"]},
                          "parent": {"instance": "arm", "frame": "flange"},
                          "transform": ZERO})
    resolved = call("resolve_assembly", {"spec": {"id": fixture, "instances": instances}})
    model = resolved["result"]
    context = client.context
    out: dict[str, Any] = {"model_revision": model.get("revision"), "draft_revision": revision,
                           "client": client, "steps": [], "approvals": call(
                               "list_approvals", {"project": "gate"})["result"]["approvals"],
                           "model": context.resolution(model["handle"]).model}
    for target in targets:
        exported = call("export_model", {
            "model": model["handle"], "target": target,
            "allow_approximations": ["geometry.mesh.collision", *(
                ["joint.mimic"] if target == "sdf" else [])]})["result"]
        out[target] = work / exported["path"]
        out[f"{target}_digest"] = exported["digest"]
        out[f"{target}_handle"] = exported["artifact"]
        out[f"{target}_producer"] = context.handles.resolve(
            exported["artifact"], "artifact", session=context.session,
            workspace=context.workspace).made_by
    return out


def static_reports(made: dict[str, Any], build: bool) -> list[tuple[str, Any]]:
    """verify_artifact on each export: the level that reads files, and with build the ROS
    build level. Run before any fault is planted in an export, as a user would have."""
    client = made["client"]
    levels = [("ros2_description", "generated"), ("mjcf", "compile")]
    if build:  # as an operator would start rdsa with --allow-network --allow-build
        client.context.privacy.network = client.context.privacy.execution = True
        levels.append(("ros2_description", "build"))
    from rdsa.readiness import physical_report
    from rdsa.rules.physical import audit

    # The masses and inertias as MuJoCo needs them: the physical stage. Not measured values.
    found: list[tuple[str, Any]] = [("physical-mjcf.json", physical_report(
        audit(made["model"], "mjcf"), made["model_revision"]))]
    for target, level in levels:
        answer = client.call("verify_artifact", {
            "artifact": made[f"{target}_handle"], "level": level,
            "allow_network": level == "build"}).model_dump(mode="json", by_alias=True)
        if answer.get("result") is not None:
            found.append((f"verify-{target}-{level}.json", answer["result"]))
        else:  # refused: say why, the handover then shows the stage as not run
            print(f"verify_artifact {target} {level}: {answer.get('summary')}",
                  file=sys.stderr)
    return found


def write_handover(out: Path, options: Any, made: dict[str, Any], reports: list[Any],
                   oracle: Any, gate_report: dict[str, Any]) -> Any:
    from rdsa.contracts.evidence import digest_of, identify
    from rdsa.handover.engineering import Made, Workflow, bind, write_evidence
    from rdsa.handover.render import write

    artifacts = [Made(target=t, artifact=identify(made[t]), producer=made[f"{t}_producer"],
                      model_revision=made["model_revision"], location=f"work/{made[t].name}")
                 for t in ("ros2_description", "mjcf")]
    arguments = {"fixture": options.fixture, "fault": options.fault,
                 "without": sorted(options.without), "build": options.build}
    steps = (f"python3 tests/runtime_gate/run_gate.py OUT --fixture {options.fixture}"
             + (f" --fault {options.fault}" if options.fault else "")
             + "".join(f" --without {w}" for w in options.without)
             + (" --build" if options.build else ""),
             "python3 tests/runtime_gate/oracles.py --check",
             "source /opt/ros/jazzy/setup.bash  # for tf; without it tf is not_run")
    reports = [*reports, ("gate.json", gate_report)]
    bundle = bind(made["model"], artifacts=artifacts, reports=reports,
                  approvals=made["approvals"], oracles=[oracle.data],
                  workflow=Workflow(id=f"runtime-gate/{options.fixture}",
                                    kind="export and verify", plan_sha256=digest_of(arguments),
                                    steps=("author", "approve", "export ros2_description",
                                           "export mjcf", "verify", "runtime gate")),
                  approved_losses=["geometry.mesh.collision"],
                  reproduce=steps, title=f"{options.fixture} handover", mode="redacted",
                  private=(str(out),))
    folder = out / "handover"
    write(bundle, folder, private=(str(out),))
    write_evidence(bundle, folder, reports, private=(str(out),))
    return bundle


def reverse_mjcf_axis(folder: Path, joint: str) -> None:
    """An adapter regression in the MuJoCo export only: one hinge turns the other way."""
    import xml.etree.ElementTree as ET

    model = next(folder.rglob("mujoco.json")).parent
    manifest = json.loads((model / "mujoco.json").read_text())
    path = model / manifest["model"]
    tree = ET.parse(path)
    found = [j for j in tree.iter("joint") if j.get("name") == joint]
    if len(found) != 1:
        raise SystemExit(f"no single joint {joint} in {path.name}")
    axis = [-float(v) + 0.0 for v in found[0].get("axis", "0 0 1").split()]
    found[0].set("axis", " ".join(repr(v) for v in axis))
    tree.write(path, encoding="unicode")


def reverse_sdf_axis(folder: Path, joint: str) -> None:
    """An adapter regression in the Gazebo export only: one hinge turns the other way."""
    import xml.etree.ElementTree as ET

    model = next(folder.rglob("gazebo.json")).parent
    path = model / "model.sdf"
    tree = ET.parse(path)
    found = [j for j in tree.iter("joint") if j.get("name") == joint]
    if len(found) != 1 or found[0].find("axis/xyz") is None:
        raise SystemExit(f"no single joint {joint} with an axis in {path.name}")
    xyz = found[0].find("axis/xyz")
    xyz.text = " ".join(repr(-float(v) + 0.0) for v in (xyz.text or "0 0 1").split())
    tree.write(path, encoding="unicode")


def capture_tf(package: Path, workspace: Path, oracle: Path, out: Path) -> dict[str, Any]:
    if not os.environ.get("ROS_DISTRO") or shutil.which("ros2") is None:
        return {"status": "not_run", "reason": "no sourced ROS 2 here: TF was not captured",
                "runtimes": [{"name": "ros2", "version": None,
                              "detail": "source /opt/ros/jazzy/setup.bash"}]}
    python = shutil.which("python3") or sys.executable  # the Python of ROS
    done = subprocess.run([python, str(ROOT / "rdsa" / "rdsa" / "verify" / "tf_capture.py"),
                           str(package), str(workspace), str(oracle), str(out)],
                          capture_output=True, text=True, check=False)
    if not out.is_file():
        return {"status": "failed", "reason": "tf_capture.py wrote nothing",
                "log": (done.stdout + done.stderr)[-4000:], "runtimes": []}
    return json.loads(out.read_text())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--fixture", choices=("demo_cell", "analytic_arm"), default="demo_cell")
    parser.add_argument("--fault", choices=sorted(FAULTS))
    parser.add_argument("--without", choices=("tf", "mujoco", "gazebo"), action="append",
                        default=[])
    parser.add_argument("--with", dest="also", choices=("gazebo",), action="append",
                        default=[], help="Also run an optional runtime (#495)")
    parser.add_argument("--history", type=Path)
    parser.add_argument("--label")
    parser.add_argument("--build", action="store_true",
                        help="Also verify the ROS package at the build level (needs ROS 2)")
    options = parser.parse_args(argv)
    from rdsa.contracts.evidence import identify
    from rdsa.verify import gazebo_observe, mujoco_observe
    from rdsa.verify import runtime_gate as gate

    out = options.out.resolve()
    if out.exists():
        raise SystemExit(f"{out} exists")
    source, work = out / "source", out / "work"
    if options.fixture == "demo_cell":
        demo_robot.write(source)
    else:
        write_analytic(source)
    work.mkdir(parents=True)
    oracle_file = HERE / "oracles" / f"{options.fixture}.json"
    oracle = gate.load_oracle(oracle_file)  # frozen before any adapter runs
    where, what = FAULTS[options.fault] if options.fault else ("none", [])
    inputs = {p.relative_to(source).as_posix(): identify(p).digest
              for p in sorted(source.rglob("*")) if p.is_file()}
    gazebo = "gazebo" in options.also or "gazebo" in options.without
    if where == "sdf" and not gazebo:
        raise SystemExit(f"--fault {options.fault} needs --with gazebo")
    targets = ("ros2_description", "mjcf", *(("sdf",) if gazebo else ()))
    made = author(options.fixture, source, work, what if where == "source" else [],  # type: ignore[arg-type]
                  targets)
    reports = static_reports(made, options.build and bool(os.environ.get("ROS_DISTRO")))
    if where == "mjcf":
        reverse_mjcf_axis(made["mjcf"], str(what))
    if where == "sdf":
        reverse_sdf_axis(made["sdf"], str(what))
    package = next(p for p in made["ros2_description"].iterdir() if p.is_dir())
    observations = []
    if "tf" in options.without:
        observations.append(gate.not_run("tf", "TF was withheld on purpose (--without tf)"))
    else:
        capture = capture_tf(package, out / "ws", oracle_file, out / "tf.json")
        observations.append(gate.tf_observation(capture, identify(package)))
    if "mujoco" in options.without:
        observations.append(gate.not_run("mujoco",
                                         "MuJoCo was withheld on purpose (--without mujoco)"))
    else:
        observations.append(mujoco_observe.observe(made["mjcf"], oracle))
    if gazebo and "gazebo" in options.without:
        observations.append(gate.not_run("gazebo",
                                         "Gazebo was withheld on purpose (--without gazebo)"))
    elif gazebo:
        observations.append(gazebo_observe.observe(made["sdf"], oracle))
    report = gate.evaluate(oracle, observations, subject={
        "fixture": options.fixture, "inputs": inputs, "model_revision": made["model_revision"],
        "fault": {"name": options.fault, "where": where} if options.fault else None,
        "artifacts": {t: made[f"{t}_digest"] for t in targets}},
        required=(*gate.REQUIRED_RUNTIMES, *(("gazebo",) if gazebo else ())))
    (out / "gate.json").write_text(gate.as_json(report))
    if options.history:
        gate.History(options.history).record(report, options.label or options.fault or "input")
    bundle = write_handover(out, options, made, reports, oracle, report)
    (out / "handover.json").write_text(bundle.model_dump_json(by_alias=True, indent=1))
    worst = report["worst_failing"]
    print(json.dumps({"status": report["status"], "failing": {
        k: sorted(v) for k, v in gate.named_failures(report).items()},
        "worst": worst and {k: worst[k] for k in ("runtime", "case", "frame", "position_m",
                                                  "angle_rad")}}))
    return {"pass": 0, "fail": 1}.get(report["status"], 2)


if __name__ == "__main__":
    sys.exit(main())
