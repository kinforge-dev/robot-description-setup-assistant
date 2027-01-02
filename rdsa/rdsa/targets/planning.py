"""Planning targets: a MoveIt 2 configuration beside its description package (#257).

``moveit_config`` writes two packages into the destination: the description, exactly as the
target ros2_description writes it, and <robot>_moveit_config on top of it
(rdsa.export.moveit). Its verifier has two levels:

- generated: the files, read. Every name of the SRDF is in the URDF, the arm chain holds the
  joints of the manifest, home is within limits, the YAML parses, the digests hold;
- planning: rdsa/rdsa/verify/moveit_check.py builds both packages in a fresh workspace with one
  worker, starts move_group with and without a prefix, compares the TCP and flange from
  compute_fk with RDSA's forward kinematics, plans to a reachable pose of the TCP, and checks
  that an unreachable goal and a goal inside an obstacle are refused. Needs ROS 2 Jazzy with
  MoveIt; without them those checks are not_run, never pass.

Both levels end with the check ``execution`` not_run: the package is planning only.

With the option ``execution: mock`` (#463), the export also writes the <robot>_control package
of ros2_control_mock, and the MoveIt package executes on its controllers. That needs an
acceleration limit on every planned joint (timed plans only); without them it is refused. The
level ``execution`` then runs rdsa/rdsa/verify/execute_check.py: it starts execute.launch.py
with and without a prefix, plans and moves the arm and the gripper through move_group, compares
the joint states that the mock reached with each goal, checks that a single description and a
single joint state publisher exist, and that an execution fails once the arm controller is
deactivated. Real hardware stays not_run.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Check, CheckStatus, Diagnostic, DiagnosticError
from rdsa.contracts.evidence import Runtime

from . import (
    CATALOG_OR_AUTHORED,
    ExportJob,
    ExportOutput,
    Options,
    Probe,
    Support,
    Target,
    Verifier,
)

SUPPORT: dict[str, Support] = {
    "joint.*": "preserved", "inertial": "preserved", "geometry.*": "preserved",
    "material": "preserved", "frame.tcp": "mapped", "extension.*": "preserved",
    "kinematic.closed_loop": "unsupported",
}
NOTES = {
    "frame.tcp": "the TCP becomes the link of pose goals; MoveIt solves IK for the flange",
    "kinematic.closed_loop": "URDF is a tree",
}
LEVELS: dict[str, tuple[str, ...]] = {
    "generated": ("files", "static"),
    "planning": ("files", "static", "build", "plugins", "load", "groups", "fk", "plan",
                 "unreachable", "collision"),
    "execution": ("files", "static", "build", "plugins", "load", "controllers", "execute",
                  "gripper", "publishers", "description", "inactive"),
}
MOVEIT_PACKAGES = ("moveit_ros_move_group", "moveit_kinematics", "moveit_planners_ompl",
                   "moveit_configs_utils", "moveit_simple_controller_manager")
SCRIPT = Path(__file__).resolve().parents[1] / "verify" / "moveit_check.py"
EXECUTE_SCRIPT = Path(__file__).resolve().parents[1] / "verify" / "execute_check.py"


class CollisionPair(Options):
    link1: str
    link2: str
    why: str


class MoveItOptions(Options):
    ros_distro: Literal["jazzy"] = "jazzy"
    tcp: str | None = Field(default=None, description="The named frame of pose goals, such as "
                            "gripper.tcp; default the TCP of the tool on the flange")
    home: dict[str, float] = Field(default_factory=dict, description="Home of the arm joints, "
                                   "rad or m; checked against the limits. A gripper joint's "
                                   "value goes in the gripper group's home state")
    tip: Literal["tcp", "flange"] = Field(default="tcp", description="Where the arm group's "
                                         "chain ends: the TCP, so pose goals need no tip "
                                         "change, or the flange")
    accept_collision_exclusions: tuple[str, ...] = Field(
        default=(), description="Proposed exclusions to apply: keys link1|link2 of "
        "collisions_proposed.yaml, or a whole reason, Coupled or Rigid")
    acceleration_limits: dict[str, float] = Field(
        default_factory=dict, description="Your acceleration limit of every planned joint, "
        "rad/s² or m/s²; without them plans are paths without timing")
    disable_collisions: tuple[CollisionPair, ...] = Field(
        default=(), description="Pairs you disable yourself, each with why it is safe, such "
        "as two bodies that overlap in every pose")
    execution: Literal["off", "mock"] = Field(
        default="off", description="off: planning only. mock: also write the ros2_control "
        "package on mock hardware and execute plans on its controllers (execute.launch.py); "
        "needs acceleration_limits for every planned joint")


def export_moveit(job: ExportJob) -> ExportOutput:
    from rdsa.export.moveit import files, plan_setup

    from .builtin import export_ros2

    description = export_ros2(job)
    package = job.destination / (description.entry or "")
    xacros = sorted((package / "urdf").glob("*.urdf.xacro"))
    if len(xacros) != 1:
        raise DiagnosticError([Diagnostic(
            code="TARGET_SOURCE_MISSING", category="internal",
            message="the description package has no single urdf/*.urdf.xacro",
            next_action="Report this: ros2_description wrote an unexpected package.")])
    options: MoveItOptions = job.options  # type: ignore[assignment]
    if options.execution == "mock" and not options.acceleration_limits:
        # Before anything is written: only timed plans may be sent to controllers.
        raise DiagnosticError([Diagnostic(
            code="PLANNING_EXECUTION_UNTIMED", path="options.execution",
            message="execution needs timed plans, and MoveIt times a plan only with an "
                    "acceleration limit on every planned joint; none are given and RDSA "
                    "makes none up",
            next_action="Give acceleration_limits for every planned joint, from the robot's "
                        "datasheet, or export with execution off (planning only).")])
    import xml.etree.ElementTree as ET

    urdf = (package / "urdf" / xacros[0].name.replace(".urdf.xacro", ".urdf")).read_text(
        encoding="utf-8")
    links = {link.get("name", "") for link in ET.fromstring(urdf).iter("link")}
    setup = plan_setup(job.model, description=package.name, xacro=xacros[0].name,
                       urdf_links=links, tcp=options.tcp, home=dict(options.home),
                       accept=tuple(options.accept_collision_exclusions),
                       declared=tuple((p.link1, p.link2, p.why)
                                      for p in options.disable_collisions),
                       accelerations=dict(options.acceleration_limits), tip=options.tip,
                       gripper_states=_gripper_states(job.source))
    written = list(description.files)
    execution = None
    if options.execution == "mock":
        from rdsa.export import control

        layout = control.plan(setup, 100, ("arm", "gripper") if setup.gripper_joints
                              else ("arm",))
        name, control_files = control.files(setup, layout)
        _write(job.destination / name, control_files, written)
        execution = {"package": name, "xacro": f"{setup.robot}_control.urdf.xacro",
                     "controllers": layout["controllers"]}
    _write(job.destination / setup.package, files(setup, execution), written)
    assumptions = (
        *description.assumptions,
        "Execution on mock hardware only (execute.launch.py); never connects to a robot. "
        "Update rate 100 Hz, a setting of the controller manager." if execution else
        "Planning only: no controllers; move_group starts with trajectory execution off.",
        "IK is numeric (KDL) and may miss solutions that exist.",
        "Plans are timed with the accelerations you gave." if setup.timed else
        "No acceleration limits are known: plans are paths without timing.",
        f"{len(setup.proposed)} collision exclusions are proposed, not applied: "
        "config/collisions_proposed.yaml.",
    )
    return ExportOutput(files=tuple(sorted(written)), entry=setup.package,
                        assumptions=assumptions)


def _gripper_states(source: Any) -> dict[str, dict[str, float]]:
    """Named states of each authored gripper, such as open and closed from parallel_jaws'
    stroke, by the joint names of the model (#584). A catalog gripper's are not known."""
    found: dict[str, dict[str, float]] = {}
    for part in (getattr(source, "parts", None) or {}).values():
        authored = getattr(part, "authored", None)
        effector = authored.component.definition.end_effector if authored else None
        if authored is None or effector is None:
            continue
        names = {id_: name for name, (kind, id_) in authored.ids.items() if kind == "joint"}
        for state, values in effector.states.items():
            found.setdefault(state, {}).update(
                {names[joint]: value for joint, value in values.items() if joint in names})
    return found


def _write(package: Path, contents: dict[str, str], written: list[str]) -> None:
    for path, content in contents.items():
        file = package / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
        written.append(f"{package.name}/{path}")


# The verifier ------------------------------------------------------------------------------


def _folders(path: Path) -> tuple[Path, Path]:
    """(the export folder, the moveit package)."""
    if (path / "package.xml").is_file():
        path = path.parent
    found = [p.parent for p in path.glob("*_moveit_config/package.xml")]
    if len(found) != 1:
        raise DiagnosticError([Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity=path.name,
            message="no single *_moveit_config package here",
            next_action="Give the folder that export_model wrote.")])
    return path, found[0]


def _urdf(export: Path, manifest: dict) -> str:
    folder = export / manifest["description"] / "urdf"
    named = folder / f"{manifest['robot']}.urdf"
    # A catalog assembly names its description after the parts, not after the model.
    found = [named] if named.is_file() else sorted(folder.glob("*.urdf"))
    if len(found) != 1:
        raise DiagnosticError([Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity=manifest["description"],
            message="the description package has no single urdf/*.urdf",
            next_action="Give the folder that export_model wrote.")])
    return found[0].read_text(encoding="utf-8")


def _check(id_: str, problems: list[Diagnostic], summary: str) -> Check:
    errors = [p for p in problems if p.severity == "error"]
    return Check(id=id_, status="fail" if errors else "pass", summary=summary,
                 diagnostics=tuple(problems))


def execution_check() -> Check:
    return Check(id="execution", status="not_run", required=False,
                 summary="planning only: no controllers and no execution interface; a plan is "
                         "not evidence that a robot can follow it")


def cases_for(urdf: str, manifest: dict) -> dict:
    """Cases of the planning level from the package itself: TCP and flange by RDSA's forward
    kinematics at home and at a second vector, a plan between them, a goal out of reach."""
    from rdsa.export.kinematics import joints_of, link_pose

    joints = joints_of(urdf)
    arm = manifest["groups"]["arm"]["joints"]
    home = {name: entry["value"] for name, entry in manifest["home"].items()}
    goal = {}
    for name in arm:
        limit = manifest["limits"][name]
        limit["lower"] if limit["lower"] is not None else -math.pi
        upper = limit["upper"] if limit["upper"] is not None else math.pi
        goal[name] = home[name] + 0.25 * (upper - home[name])  # a quarter of the way up
    start = dict(home)
    for name in manifest.get("groups", {}).get("gripper", {}).get("joints", []):
        limit = manifest["limits"][name]
        start[name] = goal[name] = 0.5 * ((limit["lower"] or 0.0) + (limit["upper"] or 0.0))
    tcp, flange = manifest["tcp"]["link"], manifest["tcp"]["rigid_to"]

    def poses(values: dict) -> dict:
        return {link: {"xyz": list(p.xyz), "quat": list(p.quat)} for link in {tcp, flange}
                for p in [link_pose(joints, link, values)]}

    reach = max(math.dist(link_pose(joints, link, home).xyz, (0, 0, 0)) for link in {tcp})
    target = poses(goal)[tcp]
    return {
        "prefixes": ["", "rdsa_"], "tcp_link": tcp, "flange_link": flange,
        "tip_link": manifest["groups"]["arm"]["chain"]["tip_link"],
        "base_link": manifest["groups"]["arm"]["chain"]["base_link"],
        "gripper": "gripper" in manifest["groups"], "root": next(iter(_roots(joints))),
        "tolerance": {"position_m": 1e-6, "angle_rad": 1e-6, "goal_position_m": 1e-3,
                      "goal_angle_rad": 1e-2},
        "fk": [{"label": "home", "joints": start, "expected": poses(start)},
               {"label": "goal", "joints": goal, "expected": poses(goal)}],
        "plan": {"start": start, "goal": {"tcp": target}, "goal_joints": goal, "scene": []},
        "unreachable": {"xyz": [10 * reach + 10, 0.0, 0.0], "quat": [0.0, 0.0, 0.0, 1.0]},
        "attempts": 3,
    }


def execution_cases(urdf: str, manifest: dict) -> dict:
    """Cases of the level execution: the arm from home to the goal of cases_for and back, the
    gripper leader to a quarter of its range, both through move_group onto the mock."""
    base = cases_for(urdf, manifest)
    gripper = {}
    for name in manifest.get("groups", {}).get("gripper", {}).get("joints", []):
        limit = manifest["limits"][name]
        lower, upper = limit["lower"] or 0.0, limit["upper"] or 0.0
        gripper[name] = lower + 0.25 * (upper - lower)
    mimic = {}
    import xml.etree.ElementTree as ET

    for joint in ET.fromstring(urdf).iter("joint"):
        found = joint.find("mimic")
        if found is not None and joint.get("name") in manifest.get("groups", {}).get(
                "gripper", {}).get("mimic", []):
            mimic[joint.get("name")] = [found.get("joint"), float(found.get("multiplier", 1)),
                                        float(found.get("offset", 0))]
    return {"prefixes": base["prefixes"], "controllers": manifest["execution"]["controllers"],
            "arm": {"home": {n: base["fk"][0]["joints"][n]
                             for n in manifest["groups"]["arm"]["joints"]},
                    "goal": {n: base["plan"]["goal_joints"][n]
                             for n in manifest["groups"]["arm"]["joints"]}},
            "gripper": {"goal": gripper, "mimic": mimic} if gripper else None,
            "tolerance": {"position": 2e-3}, "velocity_scaling": 0.5,
            "acceleration_scaling": 0.5}


def run_execution(export: Path, cases: dict, workspace: Path | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="rdsa-execute-", dir=workspace) as root:
        cases_file = Path(root) / "cases.json"
        cases_file.write_text(json.dumps(cases), encoding="utf-8")
        out = Path(root) / "report.json"
        python = shutil.which("python3") or "python3"
        done = subprocess.run([python, str(EXECUTE_SCRIPT), str(export), str(Path(root) / "ws"),
                               str(cases_file), str(out)], capture_output=True, text=True,
                              check=False, timeout=3600)
        if not out.is_file():
            return {"steps": [{"id": "build", "status": "fail",
                               "summary": "execute_check.py wrote nothing",
                               "log": (done.stdout + done.stderr)[-4000:]}], "versions": []}
        return json.loads(out.read_text(encoding="utf-8"))


def _roots(joints: dict) -> set[str]:
    children = {j.child for j in joints.values()}
    return {j.parent for j in joints.values() if j.parent not in children}


def run_planning(export: Path, cases: dict, workspace: Path | None = None) -> dict:
    """Run moveit_check.py with the ROS Python of this machine. Returns its report."""
    with tempfile.TemporaryDirectory(prefix="rdsa-moveit-", dir=workspace) as root:
        cases_file = Path(root) / "cases.json"
        cases_file.write_text(json.dumps(cases), encoding="utf-8")
        out = Path(root) / "report.json"
        python = shutil.which("python3") or "python3"
        done = subprocess.run([python, str(SCRIPT), str(export), str(Path(root) / "ws"),
                               str(cases_file), str(out)], capture_output=True, text=True,
                              check=False, timeout=3600)
        if not out.is_file():
            return {"steps": [{"id": "build", "status": "fail",
                               "summary": "moveit_check.py wrote nothing",
                               "log": (done.stdout + done.stderr)[-4000:]}], "versions": []}
        return json.loads(out.read_text(encoding="utf-8"))


def as_checks(report: dict) -> list[Check]:
    """One check per step id; a step that ran once per prefix fails if any run failed."""
    order: list[str] = []
    merged: dict[str, list[dict]] = {}
    for found in report["steps"]:
        if found["id"] in ("execution", "runtime", "hardware"):
            continue
        if found["id"] not in merged:
            order.append(found["id"])
            merged[found["id"]] = []
        merged[found["id"]].append(found)
    checks = []
    for id_ in order:
        runs = merged[id_]
        statuses = {r["status"] for r in runs}
        status: CheckStatus = "fail" if "fail" in statuses else \
            "not_run" if "not_run" in statuses else "pass"
        summary = "; ".join(f"prefix '{r.get('prefix', '')}': {r['summary']}"
                            if "prefix" in r else r["summary"] for r in runs)
        diagnostics = tuple(Diagnostic(**{k: v for k, v in d.items()
                                          if k in Diagnostic.model_fields})
                            for r in runs for d in r.get("diagnostics", []))
        checks.append(Check(id=id_, status=status, summary=summary[:2000],
                            diagnostics=diagnostics))
    return checks


def ros_ready(distro: str = "jazzy") -> list[Diagnostic]:
    root = Path(os.environ.get("RDSA_ROS_ROOT", "/opt/ros")) / distro
    found = []
    if not (root / "setup.bash").is_file():
        found.append(Diagnostic(code="RUNTIME_MISSING", category="environment",
                                entity=f"ros2 {distro}", message=f"ROS 2 {distro} is not "
                                "installed", next_action="Verify in the image ros:jazzy with "
                                "MoveIt; the level generated needs no ROS."))
        return found
    for name in MOVEIT_PACKAGES:
        if not (root / "share" / name).is_dir():
            found.append(Diagnostic(code="RUNTIME_MISSING", category="environment", entity=name,
                                    message=f"{name} is not installed",
                                    next_action=f"apt install ros-{distro}-"
                                                f"{name.replace('_', '-')}"))
    if shutil.which("colcon") is None or not os.environ.get("ROS_DISTRO"):
        found.append(Diagnostic(code="RUNTIME_MISSING", category="environment", entity="colcon",
                                message="no sourced ROS 2 with colcon here",
                                next_action=f"source /opt/ros/{distro}/setup.bash; install "
                                            "python3-colcon-common-extensions"))
    return found


def verify(path: Path, level: str, options: Options) -> list[Check]:
    from rdsa.export.moveit import check_static

    export, package = _folders(path)
    manifest = json.loads((package / "rdsa_moveit.json").read_text(encoding="utf-8"))
    problems = check_static(package, _urdf(export, manifest))
    missing = [p for p in problems if p.code in ("PACKAGE_FILE_MISSING",)]
    checks = [_check("files", missing + [p for p in problems if p.code == "PACKAGE_FILE_CHANGED"],
                     f"{len(manifest['generated'])} generated files"),
              _check("static", [p for p in problems if p not in missing and
                                p.code != "PACKAGE_FILE_CHANGED"],
                     "SRDF names, chain, home and YAML against the URDF")]
    if level == "planning":
        absent = ros_ready(getattr(options, "ros_distro", "jazzy"))
        if absent:
            checks += [Check(id=id_, status="not_run", summary="the runtime is missing",
                             diagnostics=tuple(absent))
                       for id_ in LEVELS["planning"] if id_ not in ("files", "static")]
        else:
            checks += as_checks(run_planning(export, cases_for(_urdf(export, manifest),
                                                               manifest)))
    if level != "execution":
        return [*checks, execution_check()]
    steps = [id_ for id_ in LEVELS["execution"] if id_ not in ("files", "static")]
    if manifest.get("execution", {}).get("mode") != "mock":
        off = Diagnostic(code="PLANNING_EXECUTION_OFF", category="input", entity=package.name,
                         message="this package was exported with execution off",
                         next_action="Export again with execution: mock and "
                                     "acceleration_limits.")
        return [*checks, *(Check(id=id_, status="not_run", summary="execution is off",
                                 diagnostics=(off,)) for id_ in steps),
                execution_check(), hardware_check()]
    absent = ros_ready(getattr(options, "ros_distro", "jazzy")) + [
        d for d in control_ready(getattr(options, "ros_distro", "jazzy"))
        if d.entity in CONTROL_PACKAGES]
    if absent:
        ran = [Check(id=id_, status="not_run", summary="the runtime is missing",
                     diagnostics=tuple(absent)) for id_ in steps]
    else:
        cases = execution_cases(_urdf(export, manifest), manifest)
        ran = [c.model_copy(update={"required": False})
               if c.id == "gripper" and cases["gripper"] is None else c
               for c in as_checks(run_execution(export, cases))]
    statuses = {c.status for c in ran if c.required}
    status: CheckStatus = "fail" if "fail" in statuses else \
        "not_run" if "not_run" in statuses or not ran else "pass"
    executed = Check(id="execution", status=status, summary="plans executed on mock hardware "
                     "and the joint states reached each goal" if status == "pass" else
                     f"execution on mock hardware: {status}")
    return [*checks, *ran, executed, hardware_check()]


def probe(level: str) -> Probe:
    if level == "generated":
        return Probe(available=True)
    missing = ros_ready()
    if level == "execution":
        missing += [d for d in control_ready() if d.entity in CONTROL_PACKAGES]
    return Probe(available=not missing, missing=tuple(missing), runtimes=runtime())


def runtime() -> tuple[Runtime, ...]:
    root = Path(os.environ.get("RDSA_ROS_ROOT", "/opt/ros")) / "jazzy"
    return (Runtime(name="ros2", version="jazzy" if root.is_dir() else None),
            *(Runtime(name=name, version="installed" if (root / "share" / name).is_dir()
                      else None) for name in MOVEIT_PACKAGES))


def moveit_config() -> Target:
    return Target(
        id="moveit_config", format="ROS 2 packages", version="rdsa.moveit/1",
        title="MoveIt 2 planning configuration with its description package",
        target_version="jazzy", options=MoveItOptions, support=SUPPORT, notes=NOTES,
        export=export_moveit,
        verifier=Verifier(levels=LEVELS, verify=verify, probe=probe, runtime=runtime),
        sources=CATALOG_OR_AUTHORED)


# ros2_control with mock hardware (#258) --------------------------------------------------------

CONTROL_LEVELS: dict[str, tuple[str, ...]] = {
    "generated": ("files", "static"),
    "mock": ("files", "static", "build", "controllers", "interfaces", "trajectory", "mimic",
             "publishers", "duplicate"),
}
CONTROL_PACKAGES = ("controller_manager", "hardware_interface", "joint_trajectory_controller",
                    "joint_state_broadcaster")
CONTROL_SCRIPT = Path(__file__).resolve().parents[1] / "verify" / "control_check.py"


class ControlOptions(Options):
    ros_distro: Literal["jazzy"] = "jazzy"
    hardware: str = Field(default="mock", description="Only mock: a real driver is refused "
                          "with the inputs it would need")
    update_rate_hz: int = Field(default=100, ge=1, le=10000, description="Of the controller "
                                "manager; a setting, not a property of the robot")
    controllers: tuple[Literal["arm", "gripper"], ...] | None = Field(
        default=None, description="Default: arm, and gripper when the tool has joints")


def export_control(job: ExportJob) -> ExportOutput:
    import xml.etree.ElementTree as ET

    from rdsa.export import control
    from rdsa.export.moveit import plan_setup

    from .builtin import export_ros2

    options: ControlOptions = job.options  # type: ignore[assignment]
    control.refuse_driver(options.hardware)  # before anything is written
    description = export_ros2(job)
    package = job.destination / (description.entry or "")
    xacros = sorted((package / "urdf").glob("*.urdf.xacro"))
    urdf = (package / "urdf" / xacros[0].name.replace(".urdf.xacro", ".urdf")).read_text(
        encoding="utf-8")
    links = {link.get("name", "") for link in ET.fromstring(urdf).iter("link")}
    setup = plan_setup(job.model, description=package.name, xacro=xacros[0].name,
                       urdf_links=links)
    wanted = options.controllers if options.controllers is not None else (
        ("arm", "gripper") if setup.gripper_joints else ("arm",))
    layout = control.plan(setup, options.update_rate_hz, tuple(wanted))
    name, written_files = control.files(setup, layout)
    written = list(description.files)
    for path, content in written_files.items():
        file = job.destination / name / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
        written.append(f"{name}/{path}")
    return ExportOutput(files=tuple(sorted(written)), entry=name, assumptions=(
        *description.assumptions,
        "Mock hardware only (mock_components/GenericSystem): never connects to a robot.",
        "Position commands; no gains, credentials, addresses or calibration are generated.",
        "Mimic joints have state interfaces only; the mock moves them with their leader.",
        f"Update rate {options.update_rate_hz} Hz: a setting of the controller manager."))


def _control_folders(path: Path) -> tuple[Path, Path]:
    if (path / "package.xml").is_file():
        path = path.parent
    found = [p.parent for p in path.glob("*_control/package.xml")]
    if len(found) != 1:
        raise DiagnosticError([Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity=path.name,
            message="no single *_control package here",
            next_action="Give the folder that export_model wrote.")])
    return path, found[0]


def control_cases(urdf: str, manifest: dict) -> dict:
    """Targets a quarter of the way from the initial state to each upper limit."""
    import xml.etree.ElementTree as ET

    joints = {j["name"]: j for j in manifest["joints"]}
    targets: dict[str, dict[str, float]] = {}
    limits = {}
    for controller, names in manifest["controllers"].items():
        targets[controller] = {}
        for name in names:
            joint = joints[name]
            lower = joint["lower"] if joint["lower"] is not None else -math.pi
            upper = joint["upper"] if joint["upper"] is not None else math.pi
            limits[name] = [lower, upper]
            targets[controller][name] = joint["initial"] + 0.25 * (upper - joint["initial"])
    mimic = {}
    for joint in ET.fromstring(urdf).iter("joint"):
        found = joint.find("mimic")
        if found is not None and joint.get("name") in joints:
            mimic[joint.get("name")] = [found.get("joint"), float(found.get("multiplier", 1)),
                                        float(found.get("offset", 0))]
    return {"prefixes": ["", "rdsa_"],
            "commanded": [j["name"] for j in manifest["joints"] if j["command"]],
            "states_only": [j["name"] for j in manifest["joints"] if not j["command"]],
            "controllers": manifest["controllers"], "targets": targets, "limits": limits,
            "mimic": mimic, "tolerance": {"position": 1e-3}, "duration_s": 2.0}


def run_control(export: Path, cases: dict, workspace: Path | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="rdsa-control-", dir=workspace) as root:
        cases_file = Path(root) / "cases.json"
        cases_file.write_text(json.dumps(cases), encoding="utf-8")
        out = Path(root) / "report.json"
        python = shutil.which("python3") or "python3"
        done = subprocess.run([python, str(CONTROL_SCRIPT), str(export), str(Path(root) / "ws"),
                               str(cases_file), str(out)], capture_output=True, text=True,
                              check=False, timeout=3600)
        if not out.is_file():
            return {"steps": [{"id": "build", "status": "fail",
                               "summary": "control_check.py wrote nothing",
                               "log": (done.stdout + done.stderr)[-4000:]}], "versions": []}
        return json.loads(out.read_text(encoding="utf-8"))


def control_ready(distro: str = "jazzy") -> list[Diagnostic]:
    found = [d for d in ros_ready(distro) if d.entity not in MOVEIT_PACKAGES]
    root = Path(os.environ.get("RDSA_ROS_ROOT", "/opt/ros")) / distro
    if (root / "setup.bash").is_file():
        found += [Diagnostic(code="RUNTIME_MISSING", category="environment", entity=name,
                             message=f"{name} is not installed",
                             next_action=f"apt install ros-{distro}-{name.replace('_', '-')}")
                  for name in CONTROL_PACKAGES if not (root / "share" / name).is_dir()]
    return found


def hardware_check() -> Check:
    return Check(id="hardware", status="not_run", required=False,
                 summary="mock hardware only: nothing here is evidence that a real robot or "
                         "its driver works")


def control_verify(path: Path, level: str, options: Options) -> list[Check]:
    from rdsa.export import control

    export, package = _control_folders(path)
    manifest = json.loads((package / control.MANIFEST).read_text(encoding="utf-8"))
    urdf = _urdf(export, manifest)
    changed = [Diagnostic(code="PACKAGE_FILE_CHANGED", severity="warning", entity=p,
                          category="artifact", message=f"{p} is not as written")
               for p, want in manifest["generated"].items()
               if not (package / p).is_file() or control.digest(
                   (package / p).read_text(encoding="utf-8")) != want]
    checks = [_check("files", changed, f"{len(manifest['generated'])} generated files"),
              _check("static", control.check_static(package, urdf),
                     "joints, interfaces and controllers against the URDF")]
    if level == "mock":
        absent = control_ready(getattr(options, "ros_distro", "jazzy"))
        if absent:
            checks += [Check(id=id_, status="not_run", summary="the runtime is missing",
                             diagnostics=tuple(absent))
                       for id_ in CONTROL_LEVELS["mock"] if id_ not in ("files", "static")]
        else:
            report = run_control(export, control_cases(urdf, manifest))
            report["steps"] = [s for s in report["steps"] if s["id"] not in ("hardware",
                                                                              "trace")]
            checks += as_checks(report)
    return [*checks, hardware_check()]


def control_probe(level: str) -> Probe:
    if level == "generated":
        return Probe(available=True)
    missing = control_ready()
    return Probe(available=not missing, missing=tuple(missing))


def ros2_control_mock() -> Target:
    return Target(
        id="ros2_control_mock", format="ROS 2 packages", version="rdsa.control/1",
        title="ros2_control with mock hardware, beside its description package",
        target_version="jazzy", options=ControlOptions, support=SUPPORT, notes=NOTES,
        export=export_control,
        verifier=Verifier(levels=CONTROL_LEVELS, verify=control_verify, probe=control_probe),
        sources=CATALOG_OR_AUTHORED)
