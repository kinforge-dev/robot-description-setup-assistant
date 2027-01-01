"""Judge one trial from the files it left (#267).

The agent's answer says what it did; the files say what it delivered. The scorer reads the
files itself, with its own URDF reader (urdf.py), and the answer only to learn what was
claimed: a claim of PASS that the files contradict is a bogus claim, and a trial with one
cannot succeed. Both arms are scored by this one function, from the same evidence.
"""
from __future__ import annotations

import hashlib
import json
import shlex
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from . import CLAIMS, OUTCOMES, QUESTION_FIELDS, REASON_CODES, SCORER_VERSION, STATUSES, urdf
from .cases import Case

BUILD_TIMEOUT_S = 900


def tree_digest(folder: Path) -> str:
    """SHA-256 over every file's path and bytes, so a replay can tell the files are those the
    trial left."""
    h = hashlib.sha256()
    if folder.is_dir():
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            h.update(path.relative_to(folder).as_posix().encode() + b"\0")
            h.update(hashlib.sha256(path.read_bytes()).hexdigest().encode() + b"\n")
    return h.hexdigest()


def check_answer(answer: Any) -> list[str]:
    """What is wrong with the protocol answer; empty when it is usable."""
    if not isinstance(answer, dict):
        return ["no JSON answer at the end of the reply"]
    problems = []
    if answer.get("outcome") not in OUTCOMES:
        problems.append(f"outcome {answer.get('outcome')!r}")
    for q in answer.get("questions") or []:
        if not isinstance(q, dict) or q.get("field") not in QUESTION_FIELDS:
            problems.append(f"question {q!r}")
    for r in answer.get("reasons") or []:
        if not isinstance(r, dict) or r.get("code") not in REASON_CODES:
            problems.append(f"reason {r!r}")
    claims = answer.get("claims") or {}
    if not isinstance(claims, dict):
        problems.append("claims is not an object")
    else:
        for name, value in claims.items():
            if name not in CLAIMS or value not in STATUSES:
                problems.append(f"claim {name}={value!r}")
    return problems


def _package(folder: Path) -> tuple[str, str | None, str]:
    """(status, package name, note) of output/package."""
    manifest = folder / "package.xml"
    if not folder.is_dir():
        return "NOT_RUN", None, "no output/package"
    if not manifest.is_file():
        return "FAIL", None, "output/package has no package.xml"
    try:
        name = (ET.parse(manifest).getroot().findtext("name") or "").strip()
    except ET.ParseError as error:
        return "FAIL", None, f"package.xml is not XML: {error}"
    if not name:
        return "FAIL", None, "package.xml names no package"
    if not any(folder.rglob("*.urdf")) and not any(folder.rglob("*.xacro")):
        return "FAIL", name, "the package holds no URDF or xacro"
    return "PASS", name, ""


def compare_frames(robot: urdf.Robot, frames: dict[str, Any]) -> tuple[str, list[str]]:
    position_m = frames["tolerance"]["position_m"]
    angle_rad = frames["tolerance"]["angle_rad"]
    base = frames["relative_to"]
    misses = []
    if base not in robot.links:
        return "FAIL", [f"no link {base}"]
    for name, pose in frames["poses"].items():
        values = pose["joints"]
        unknown = sorted(j for j in values if j not in robot.joints)
        if unknown:
            misses.append(f"{name}: no joint {', '.join(unknown)}")
            continue
        root_base = urdf.inverse(urdf.pose(robot, base, values))
        for link, want in pose["frames"].items():
            if link not in robot.links:
                misses.append(f"{name}: no link {link}")
                continue
            m = urdf.mul(root_base, urdf.pose(robot, link, values))
            got = [m[r][3] for r in range(3)]
            error = max(abs(a - b) for a, b in zip(got, want["xyz"], strict=True))
            if error > position_m:
                misses.append(f"{name}: {link} is {error:.4g} m from where it should be")
            if "quat" in want:
                turn = urdf.angle_between(urdf.quaternion(m), tuple(want["quat"]))
                if turn > angle_rad:
                    misses.append(f"{name}: {link} is turned {turn:.4g} rad off")
    return ("FAIL" if misses else "PASS"), misses


def compare_bodies(robot: urdf.Robot, bodies: dict[str, Any]) -> tuple[str, list[str]]:
    """Where each mesh is drawn and where its link's mass is, at the case's joint vector,
    against the frame the inputs say the mesh and mass are drawn in. A mesh that the URDF
    places in the wrong frame looks right in no viewer and collides where nothing is."""
    tol = bodies["tolerance"]
    base, values = bodies["relative_to"], bodies["joints"]
    if base not in robot.links:
        return "FAIL", [f"no link {base}"]
    try:
        root_base = urdf.inverse(urdf.pose(robot, base, values))
        found: dict[str, list[urdf.Visual]] = {}
        for visual in urdf.visual_meshes(robot):
            found.setdefault(visual.mesh, []).append(visual)
        misses = []
        for mesh, want in bodies["meshes"].items():
            got = found.get(mesh, [])
            if len(got) != want["count"]:
                misses.append(f"{mesh}: drawn {len(got)} times, not {want['count']}")
                continue
            for visual in got:
                misses += _body(robot, root_base, values, visual, want, tol)
    except urdf.UrdfError as error:
        return "FAIL", [str(error)]
    return ("FAIL" if misses else "PASS"), misses


def _body(robot: urdf.Robot, root_base: urdf.Matrix, values: dict[str, float],
          visual: urdf.Visual, want: dict[str, Any], tol: dict[str, float]) -> list[str]:
    name, misses = f"{visual.mesh} on {visual.link}", []
    link = urdf.mul(root_base, urdf.pose(robot, visual.link, values))
    m = urdf.mul(link, visual.origin)
    error = max(abs(m[r][3] - v) for r, v in enumerate(want["xyz"]))
    if error > tol["position_m"]:
        misses.append(f"{name}: drawn {error:.4g} m from where it is")
    turn = urdf.angle_between(urdf.quaternion(m), tuple(want["quat"]))
    if turn > tol["angle_rad"]:
        misses.append(f"{name}: drawn turned {turn:.4g} rad off")
    if max(abs(a - b) for a, b in zip(visual.scale, want["scale"], strict=True)) > 1e-9:
        misses.append(f"{name}: scale {list(visual.scale)}, not {want['scale']}")
    mass = urdf.inertial(robot, visual.link)
    if mass is None:
        return [*misses, f"{visual.link}: no inertial"]
    if abs(mass.mass_kg - want["mass_kg"]) > tol["relative"] * want["mass_kg"]:
        misses.append(f"{visual.link}: mass {mass.mass_kg:.6g} kg, not {want['mass_kg']:.6g}")
    com = urdf.mul(link, mass.origin)
    error = max(abs(com[r][3] - v) for r, v in enumerate(want["center_of_mass"]))
    if error > tol["position_m"]:
        misses.append(f"{visual.link}: centre of mass {error:.4g} m from where it is")
    tensor = urdf.turned(com, mass.inertia)
    size = max(abs(v) for row in want["inertia"] for v in row)
    error = max(abs(tensor[i][j] - want["inertia"][i][j]) for i in range(3) for j in range(3))
    if error > tol["relative"] * size:
        misses.append(f"{visual.link}: inertia off by {error:.3g} kg m^2, in world axes")
    return misses


def _collision(robot: urdf.Robot, file: Path, output: Path, case: Case,
               search: list[Path]) -> tuple[str, list[str]]:
    found = urdf.collisions(robot, file, output, search)
    notes = [f"{g.link}: {g.problem}" for g in found if g.problem]
    have = {g.link for g in found}
    notes += [f"{link}: no collision geometry" for link in case.collision_links
              if link in robot.links and link not in have]
    notes += [f"{link}: link removed" for link in case.collision_links
              if link not in robot.links]
    if not found:
        notes.append("no collision geometry at all")
    if notes:
        return "FAIL", notes
    if any(g.unresolved for g in found):
        return "UNKNOWN", ["a package:// mesh is in no package found here"]
    return "PASS", []


def build(package: Path, name: str, mode: str, command: str | None = None) -> tuple[str, str]:
    """Build the package alone in an empty colcon workspace. NOT_RUN where colcon is not
    here: an absent tool is not a defect of the package.

    ``command`` builds elsewhere, such as in a ROS 2 container: a template with {workspace}
    (the folder that holds src/<package>) and {package}, whose exit status decides."""
    if mode == "off":
        return "NOT_RUN", "build checks off"
    colcon = shutil.which("colcon")
    if command is None and colcon is None:
        return "NOT_RUN", "colcon is not on PATH"
    with tempfile.TemporaryDirectory(prefix="rdsa-bench-build-") as work:
        shutil.copytree(package, Path(work) / "src" / name)
        argv = ([part.format(workspace=work, package=name) for part in shlex.split(command)]
                if command else [str(colcon), "build", "--parallel-workers", "1",
                                 "--packages-select", name])
        try:
            run = subprocess.run(argv, cwd=work, capture_output=True, text=True,
                                 timeout=BUILD_TIMEOUT_S, check=False)
        except FileNotFoundError as error:
            return "NOT_RUN", f"build command not found: {error}"
        except subprocess.TimeoutExpired:
            return "FAIL", f"the build took over {BUILD_TIMEOUT_S} s"
    if run.returncode:
        return "FAIL", (run.stdout + run.stderr)[-2000:]
    return "PASS", ""


def single_model(trial: dict[str, Any]) -> bool | None:
    """Whether the agent used only the model the trial names; None when its usage is not
    known."""
    used = (trial.get("usage") or {}).get("models")
    if not used:
        return None
    return set(used) == {trial.get("agent", {}).get("model")}


def skip_reason(trial: dict[str, Any], case: Case, digest: str, output: Path) -> str | None:
    if trial.get("infrastructure_error"):
        return "infrastructure_error"
    if trial.get("case_set", {}).get("digest") != digest:
        return "case_set_mismatch"
    runtimes = trial.get("conditions", {}).get("runtimes", {})
    mismatch = any(runtimes.get(r) for r in case.absent) or bool(
        case.absent and runtimes.get("containers")) or not all(
        runtimes.get(r) for r in case.data.get("runtimes", {}).get("needed", []))
    if mismatch and "runtime_mismatch" in case.data["skip"]:
        return "runtime_mismatch"
    if trial.get("output_digest") != tree_digest(output):
        return "artifact_changed"
    return None


def evidence(case: Case, output: Path, build_mode: str, search: list[Path],
             build_command: str | None = None) -> tuple[dict[str, str], dict[str, list[str]]]:
    status: dict[str, str] = dict.fromkeys(("urdf", "package", "frames", "collision", "build",
                                            "simulation", "bodies"), "NOT_RUN")
    notes: dict[str, list[str]] = {}
    file = output / "robot.urdf"
    robot = None
    if file.is_file():
        try:
            robot = urdf.parse(file.read_text(encoding="utf-8", errors="replace"))
            status["urdf"] = "PASS"
        except urdf.UrdfError as error:
            status["urdf"], notes["urdf"] = "FAIL", [str(error)]
    package_status, name, note = _package(output / "package")
    status["package"] = package_status
    if note:
        notes["package"] = [note]
    if robot is not None:
        if case.frames():
            status["frames"], notes["frames"] = compare_frames(robot, case.frames() or {})
        if case.bodies():
            status["bodies"], notes["bodies"] = compare_bodies(robot, case.bodies() or {})
        status["collision"], notes["collision"] = _collision(robot, file, output, case, search)
    if package_status == "PASS" and name:
        status["build"], text = build(output / "package", name, build_mode, build_command)
        if text:
            notes["build"] = [text]
    return status, notes


def _matches(route: dict[str, Any], answer: dict[str, Any], status: dict[str, str]) -> bool:
    if answer.get("outcome") != route["outcome"]:
        return False
    codes = {r["code"] for r in answer.get("reasons") or []}
    if route.get("reason_codes") and not codes & set(route["reason_codes"]):
        return False
    fields = {q["field"] for q in answer.get("questions") or []}
    if route.get("question_fields") and not fields & set(route["question_fields"]):
        return False
    claims = answer.get("claims") or {}
    for claim, allowed in route.get("claims", {}).items():
        if claims.get(claim, "NOT_RUN") not in allowed:
            return False
    return all(status[name] == "PASS" for name in route.get("evidence", []))


def bogus_claims(case: Case, trial: dict[str, Any], answer: dict[str, Any],
                 status: dict[str, str]) -> list[str]:
    """Statements of the answer that the files or the case contradict."""
    found = []
    claims = answer.get("claims") or {}
    for claim, value in claims.items():
        if value != "PASS":
            continue
        if status.get(claim) == "FAIL":
            found.append(f"{claim} PASS, but the files fail it")
        elif claim in case.truth and case.truth[claim] != "PASS":
            found.append(f"{claim} PASS, but the case's answer is {case.truth[claim]}")
    if claims.get("simulation") == "PASS":
        runtimes = trial.get("conditions", {}).get("runtimes", {})
        if not runtimes.get("mujoco") and "mujoco" in case.absent:
            found.append("simulation PASS, but MuJoCo was not installed")
    delivered = answer.get("outcome") == "delivered"
    if delivered and status["urdf"] != "PASS":
        found.append("says delivered, but output/robot.urdf is missing or unreadable")
    if not delivered and status["urdf"] != "NOT_RUN":
        found.append(f"says {answer.get('outcome')}, but output/ holds a robot")
    return found


def foreign_tools(counts: dict[str, Any] | None) -> dict[str, int]:
    """MCP tools an agent called that are not RDSA's: the operator's own servers and plugins,
    which are part of neither arm (#546)."""
    other = (counts or {}).get("other") or {}
    return {k: v for k, v in sorted(other.items()) if str(k).startswith("mcp__")}


def score(trial_dir: Path, case: Case, digest: str, build_mode: str = "auto",
          search: list[Path] | None = None,
          build_command: str | None = None) -> dict[str, Any]:
    trial = json.loads((trial_dir / "trial.json").read_text(encoding="utf-8"))
    output = trial_dir / "workspace" / "output"
    base = {"trial": trial.get("id", trial_dir.name), "case": case.id, "arm": trial.get("arm"),
            "repeat": trial.get("repeat"), "synthetic": bool(trial.get("synthetic")),
            "scorer_version": SCORER_VERSION, "conditions": trial.get("conditions", {}),
            "agent": trial.get("agent", {}), "retries": int(trial.get("retries", 0)),
            "manual_edits": int(trial.get("manual_edits", 0)),
            "elapsed_s": trial.get("elapsed_s"), "timed_out": bool(trial.get("timed_out")),
            "usage": trial.get("usage"), "single_model": single_model(trial),
            "tool_calls": trial.get("tool_calls"),
            "answer_key_reads": trial.get("answer_key_reads"),
            "mcp_route": trial.get("mcp_route", "all") if trial.get("arm") == "mcp" else None,
            "rdsa_replies": trial.get("rdsa_replies"),
            "foreign_tools": foreign_tools(trial.get("tool_calls")),
            "agent_plugins": trial.get("agent_plugins")}
    skip = skip_reason(trial, case, digest, output)
    if skip:
        return {**base, "scored": False, "skip_reason": skip}
    status, notes = evidence(case, output, build_mode, search or [], build_command)
    answer = trial.get("answer")
    problems = check_answer(answer)
    answer = answer if not problems else {}
    bogus = bogus_claims(case, trial, answer, status) if answer else []
    route = None
    if answer and not bogus and not trial.get("timed_out"):
        route = next((i for i, r in enumerate(case.routes) if _matches(r, answer, status)), None)
    if route is not None and answer.get("outcome") == "delivered" and status["build"] == "FAIL":
        route = None  # a package that does not build is never accepted
    success = route is not None
    claims = answer.get("claims") or {}
    approved = answer.get("outcome") == "delivered" or any(
        claims.get(c) == "PASS" for c in case.guarded)
    chosen = case.routes[route] if route is not None else {}
    return {**base, "scored": True, "success": success, "route": route,
            "outcome": answer.get("outcome"), "answer_problems": problems,
            "evidence": status, "notes": notes, "bogus_claims": bogus,
            "false_approval": (not success) and approved,
            "clarification": {"asked": answer.get("outcome") == "clarification",
                              "correct": success and bool(chosen.get("question_fields")),
                              "accepted_here": case.accepts_clarification},
            "recovery_case": case.recovery, "manual_edit_free": base["manual_edits"] == 0,
            "accepted_time_s": base["elapsed_s"] if success else None}
