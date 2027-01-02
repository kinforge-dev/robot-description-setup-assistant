"""The host side of the Isaac Sim runner (#256): find it, run it, judge what it measured.

Which Isaac Sim: ``RDSA_ISAAC_SIM_PYTHON`` names the Python to run, either ``python.sh`` of an
Isaac Sim install or a Python with the ``isaacsim`` pip package; else ``$ISAAC_PATH/python.sh``.
Only Isaac Sim ``ISAAC_SIM_VERSION`` counts; another version, no NVIDIA GPU or no Isaac Sim at all
makes the runtime check ``not_run``, with the reason. Nothing is installed or rented.

A run is local only. The stage is copied into a private job folder, its digest is read again
there and must equal the digest of the artifact, and the result must name the same job id and
digest: a late or foreign result cannot verify these bytes. The job folder is deleted afterwards,
also on timeout or a stop; ``RDSA_ISAAC_EVIDENCE`` names a folder to keep request, result and
transcript in.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import Runtime, identify
from rdsa.targets import Probe
from rdsa.targets.isaac import ISAAC_SIM_VERSION

# Isaac Sim computes in float32: 1 mm and 1 mrad, declared, not the 0.1 mm of the URDF checks.
POSITION_M = 1e-3
ANGLE_RAD = 1e-3
ROOT_DRIFT_M = 1e-3  # a fixed base moves less; a floating base under gravity moves more
MIMIC_TOLERANCE = 1e-2  # rad or m
RUNNER = Path(__file__).with_name("isaac_runner.py")


def isaac_python() -> Path | None:
    given = os.environ.get("RDSA_ISAAC_SIM_PYTHON")
    if given:
        return Path(given)
    home = os.environ.get("ISAAC_PATH")
    if home and (Path(home) / "python.sh").is_file():
        return Path(home) / "python.sh"
    return None


def same_version(found: str | None, wanted: str) -> bool:
    """True when ``found`` is ``wanted`` up to trailing zero parts: the isaacsim wheel reports
    6.2.0.0 for Isaac Sim 6.2.0."""
    if found is None:
        return False

    def parts(text: str) -> list[str]:
        items = text.strip().split(".")
        while len(items) > 1 and items[-1] == "0":
            items.pop()
        return items
    return parts(found) == parts(wanted)


def isaac_version(python: Path, deep: bool = True) -> str | None:
    """VERSION of the install beside python.sh, or, deep only, the version of the isaacsim
    package as that Python reports it. Capability discovery is not deep: it starts no program."""
    version_file = python.parent / "VERSION"
    if version_file.is_file():
        return version_file.read_text(encoding="utf-8").split("-")[0].strip()
    if not deep:
        return None
    try:
        found = subprocess.run(
            [str(python), "-c", "import importlib.metadata as m; print(m.version('isaacsim'))"],
            capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return found.stdout.strip() or None if found.returncode == 0 else None


def gpu(deep: bool = True) -> str | None:
    """The NVIDIA GPU: by nvidia-smi when deep, else only whether the driver shows a device."""
    if os.environ.get("RDSA_ISAAC_FAKE_GPU"):  # tests with a fake runner
        return os.environ["RDSA_ISAAC_FAKE_GPU"]
    if not deep:
        devices = Path("/proc/driver/nvidia/gpus")
        return "NVIDIA GPU (driver device)" if (
            devices.is_dir() and any(devices.iterdir())) or Path("/dev/nvidia0").exists() \
            else None
    try:
        found = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total",
                                "--format=csv,noheader"], capture_output=True, text=True,
                               timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return found.stdout.strip().splitlines()[0] if found.returncode == 0 and found.stdout.strip() \
        else None


def probe(level: str, deep: bool = False) -> Probe:
    """What is here. deep (before a run) asks nvidia-smi and the Isaac Python; otherwise only
    files are read, so that listing capabilities starts no program."""
    missing: list[Diagnostic] = []
    try:
        import pxr  # noqa: F401
        runtimes = [Runtime(name="usd-core", version=_usd_version())]
    except ImportError:
        runtimes = [Runtime(name="usd-core", version=None)]
        missing.append(Diagnostic(code="RUNTIME_USD_MISSING", category="environment",
                                  message="the stage check needs usd-core",
                                  next_action="pip install usd-core"))
    if level == "runtime":
        python = isaac_python()
        version = isaac_version(python, deep) if python and python.exists() else None
        card = gpu(deep)
        runtimes += [Runtime(name="isaac_sim", version=version,
                             detail=str(python) if python else None),
                     Runtime(name="nvidia_gpu", version=card)]
        if python is None or not python.exists():
            missing.append(Diagnostic(
                code="RUNTIME_ISAAC_SIM_MISSING", category="environment",
                message="no Isaac Sim here", expected=ISAAC_SIM_VERSION,
                next_action="Install Isaac Sim " + ISAAC_SIM_VERSION + " on a machine with an "
                            "RTX GPU and set RDSA_ISAAC_SIM_PYTHON; see docs/isaac-sim.md."))
        elif version is None and not deep:
            missing.append(Diagnostic(
                code="RUNTIME_ISAAC_SIM_UNPROBED", category="environment",
                expected=ISAAC_SIM_VERSION, severity="info",
                message="the Isaac Sim version is read from its Python when a verification "
                        "runs; listing capabilities starts no program",
                next_action="Verify at level runtime; it reports the version it found."))
        elif not same_version(version, ISAAC_SIM_VERSION):
            missing.append(Diagnostic(
                code="RUNTIME_ISAAC_SIM_VERSION", category="environment",
                expected=ISAAC_SIM_VERSION, observed=version,
                message=f"Isaac Sim {version} is here; this target is for {ISAAC_SIM_VERSION}",
                next_action=f"Use Isaac Sim {ISAAC_SIM_VERSION}."))
        if card is None:
            missing.append(Diagnostic(
                code="RUNTIME_GPU_MISSING", category="environment",
                message="no NVIDIA GPU answers nvidia-smi",
                next_action="Run on a machine with an RTX GPU (NVIDIA's minimum for Isaac Sim)."))
    return Probe(available=not missing, runtimes=tuple(runtimes), missing=tuple(missing))


def _usd_version() -> str:
    from pxr import Usd

    return ".".join(map(str, Usd.GetVersion()))


def _not_run(diagnostics, summary: str) -> Check:
    return Check(id="isaac_runtime", status="not_run", summary=summary,
                 diagnostics=tuple(diagnostics))


def runtime_check(folder: Path, options) -> Check:
    found = probe("runtime", deep=True)
    if not found.available:
        return _not_run(found.missing, "Isaac Sim did not run: " + "; ".join(
            d.message for d in found.missing))
    python = isaac_python()
    assert python is not None
    digest = identify(folder).digest
    record = json.loads((folder / "isaac.json").read_text(encoding="utf-8"))
    names = json.loads((folder / "names.json").read_text(encoding="utf-8"))
    poses_file = folder / "reference_poses.json"
    reference = json.loads(poses_file.read_text(encoding="utf-8")) if poses_file.is_file() \
        else None
    job_id = uuid.uuid4().hex
    job = Path(tempfile.mkdtemp(prefix="rdsa-isaac-"))
    try:
        stage = job / "stage"
        shutil.copytree(folder, stage, symlinks=False)
        if identify(stage).digest != digest:
            return Check(id="isaac_runtime", status="fail", diagnostics=(Diagnostic(
                code="ARTIFACT_CHANGED", message="the artifact changed while it was copied",
                expected=digest, observed=identify(stage).digest),))
        mimics = {name: j["mimic"] | {"multiplier": j["mimic"].get("multiplier", 1.0),
                                      "offset": j["mimic"].get("offset", 0.0)}
                  for name, j in names["joints"].items() if j.get("mimic")}
        request = {
            "job_id": job_id, "digest": digest, "stage": str(stage / record["layer"]),
            "articulation_root": record["articulation_root"], "root_link": record["root_link"],
            "links": record["links"], "drives": record["drives"], "mimics": mimics,
            "cases": reference["cases"] if reference else [{"joints": {}}],
            "steps": getattr(options, "steps", record.get("steps", 240)),
            "isaac_sim_version_found": ISAAC_SIM_VERSION,
        }
        (job / "request.json").write_text(json.dumps(request, indent=1), encoding="utf-8")
        timeout = float(getattr(options, "timeout_s", record.get("timeout_s", 600)))
        try:
            run = subprocess.run([str(python), str(RUNNER), str(job / "request.json"),
                                  str(job / "result.json")], cwd=job, capture_output=True,
                                 text=True, timeout=timeout, check=False,
                                 env={**os.environ, "PYTHONNOUSERSITE": "1"})
        except subprocess.TimeoutExpired:
            return Check(id="isaac_runtime", status="unknown", diagnostics=(Diagnostic(
                code="JOB_TIMEOUT", unit="s", observed=timeout,
                message=f"Isaac Sim did not finish within {timeout:.0f} s",
                next_action="Raise timeout_s, or look at the machine."),))
        transcript = run.stdout + run.stderr
        _keep(job, transcript)
        result_file = job / "result.json"
        if not result_file.is_file():
            return Check(id="isaac_runtime", status="unknown", diagnostics=(Diagnostic(
                code="JOB_NO_RESULT", observed=run.returncode, evidence=transcript[-2000:],
                message="the runner wrote no result", next_action="Read the transcript."),))
        result = json.loads(result_file.read_text(encoding="utf-8"))
        return judge(result, job_id=job_id, digest=digest, record=record, names=names,
                     reference=reference, transcript=transcript)
    finally:
        shutil.rmtree(job, ignore_errors=True)


def _keep(job: Path, transcript: str) -> None:
    (job / "transcript.txt").write_text(transcript, encoding="utf-8")
    keep = os.environ.get("RDSA_ISAAC_EVIDENCE")
    if keep:
        target = Path(keep)
        target.mkdir(parents=True, exist_ok=True)
        for name in ("request.json", "result.json", "transcript.txt"):
            if (job / name).is_file():
                shutil.copy2(job / name, target / name)


def _relative(pose: dict, base: dict):
    """pose in the frame of base, both in the world."""
    from rdsa.export.kinematics import Pose, quaternion

    rb = _matrix(base["quat"])
    d = [p - b for p, b in zip(pose["xyz"], base["xyz"], strict=True)]
    xyz = tuple(sum(rb[r][c] * d[r] for r in range(3)) for c in range(3))  # R^T d
    rp = _matrix(pose["quat"])
    rel = tuple(tuple(sum(rb[k][r] * rp[k][c] for k in range(3)) for c in range(3))
                for r in range(3))
    return Pose(xyz, quaternion(rel))  # type: ignore[arg-type]


def _matrix(q):
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w)
    x, y, z, w = x / n, y / n, z / n, w / n
    return ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
            (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
            (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))


def judge(result: dict, *, job_id: str, digest: str, record: dict, names: dict,
          reference: dict | None, transcript: str = "") -> Check:
    """What a runner result says about these bytes. Pure: tests feed it results."""
    from rdsa.export.kinematics import Pose, compare_poses

    problems: list[Diagnostic] = []
    notes: list[str] = []
    if result.get("job_id") != job_id or result.get("digest") != digest:
        return Check(id="isaac_runtime", status="fail", diagnostics=(Diagnostic(
            code="JOB_RESULT_MISMATCH", expected={"job_id": job_id, "digest": digest},
            observed={"job_id": result.get("job_id"), "digest": result.get("digest")},
            message="the result belongs to another job or other bytes"),))
    if result.get("error"):
        return Check(id="isaac_runtime", status="unknown", diagnostics=(Diagnostic(
            code="JOB_RUNNER_ERROR", evidence=result["error"][-2000:],
            message="the runner stopped with an error before it could measure",
            next_action="Read the error; it may be an API change of Isaac Sim."),))
    load = result.get("phases", {}).get("load") or {}
    if not load.get("ok"):
        problems.append(Diagnostic(code="ARTIFACT_STAGE_UNREADABLE",
                                   message="Isaac Sim did not load the stage",
                                   evidence=str(load.get("error"))))
        return Check(id="isaac_runtime", status="fail", diagnostics=tuple(problems))
    expected_dofs = sorted(name for name, j in names["joints"].items()
                           if j.get("prim") and j["type"] in ("revolute", "continuous",
                                                              "prismatic"))
    if sorted(load.get("dof_names", [])) != expected_dofs:
        problems.append(Diagnostic(
            code="JOINT_DOF_MISMATCH", expected=expected_dofs,
            observed=sorted(load.get("dof_names", [])),
            message="Isaac Sim's degrees of freedom are not the moving joints of the model"))
    for link in load.get("missing_prims", []):
        problems.append(Diagnostic(code="LINK_PRIM_MISSING", entity=link,
                                   message=f"{link} has no prim in the loaded stage"))
    kinematics = result.get("phases", {}).get("kinematics") or {}
    root = record["root_link"]
    if reference is None:
        notes.append("no reference poses: kinematics reported, not compared")
    else:
        for i, (want, got) in enumerate(zip(reference["cases"], kinematics.get("cases", []),
                                            strict=False)):
            if not got.get("finite", True):
                problems.append(Diagnostic(code="JOINT_STATE_NONFINITE",
                                           message=f"case {i}: a pose is not finite"))
                continue
            base = got["poses"].get(root)
            if base is None:
                problems.append(Diagnostic(code="FRAME_MISSING", entity=root,
                                           message=f"the root link {root} was not measured"))
                continue
            expected = {k: Pose(tuple(v["xyz"]), tuple(v["quat"]))  # type: ignore[arg-type]
                        for k, v in want["poses"].items()}
            observed = {k: _relative(v, base) for k, v in got["poses"].items()}
            check = compare_poses(expected, observed, check_id=f"isaac_fk_{i}",
                                  evidence=f"Isaac Sim, case {i}", position_m=POSITION_M,
                                  angle_rad=ANGLE_RAD)
            problems += check.diagnostics
            notes.append(f"case {i}: {check.summary}")
        if len(kinematics.get("cases", [])) != len(reference["cases"]):
            problems.append(Diagnostic(code="JOB_RESULT_INCOMPLETE",
                                       expected=len(reference["cases"]),
                                       observed=len(kinematics.get("cases", [])),
                                       message="not every reference case was measured"))
    scenario = result.get("phases", {}).get("scenario") or {}
    if not scenario:
        problems.append(Diagnostic(code="JOB_RESULT_INCOMPLETE",
                                   message="the bounded scenario did not run"))
    else:
        if not scenario.get("finite", False):
            problems.append(Diagnostic(code="JOINT_STATE_NONFINITE",
                                       message="a joint speed became non-finite"))
        drift = scenario.get("root_drift_m")
        kind = record["root_attachment"]["kind"]
        if drift is None:
            problems.append(Diagnostic(code="FRAME_MISSING", entity=root,
                                       message="the root drift was not measured"))
        elif kind == "fixed" and drift > ROOT_DRIFT_M:
            problems.append(Diagnostic(
                code="KINEMATIC_ROOT_DRIFT", entity=root, unit="m", observed=drift,
                expected=f"<= {ROOT_DRIFT_M}",
                message=f"the fixed base moved {drift:.4f} m in {scenario.get('steps')} steps",
                next_action="The fixed joint to the world is missing or excluded."))
        elif kind == "floating" and drift <= ROOT_DRIFT_M:
            problems.append(Diagnostic(
                code="KINEMATIC_ROOT_HELD", entity=root, unit="m", observed=drift,
                expected=f"> {ROOT_DRIFT_M}",
                message="the floating base did not move under gravity",
                next_action="Something holds the base: look for a joint to the world."))
        else:
            notes.append(f"root {kind}: moved {drift:.2e} m in {scenario.get('steps')} steps")
        for follower, measured in (scenario.get("mimics") or {}).items():
            mimic = names["joints"][follower]["mimic"]
            want = measured["source"] * mimic.get("multiplier", 1.0) + mimic.get("offset", 0.0)
            if abs(measured["follower"] - want) > MIMIC_TOLERANCE:
                problems.append(Diagnostic(
                    code="JOINT_MIMIC_MISMATCH", entity=follower, expected=want,
                    observed=measured["follower"],
                    message=f"{follower} does not follow {mimic['joint']}"))
            else:
                notes.append(f"mimic {follower} follows {mimic['joint']}")
        for follower in record.get("mimics", []):
            if follower not in (scenario.get("mimics") or {}):
                notes.append(f"mimic {follower} UNVERIFIED: not measured")
    errors = [line for line in transcript.splitlines() if "[Error]" in line]
    for line in errors[:10]:
        problems.append(Diagnostic(code="RUNTIME_ISAAC_SIM_ERROR", severity="error",
                                   message="Isaac Sim logged an error", evidence=line[:500]))
    warnings = sum("[Warning]" in line for line in transcript.splitlines())
    versions = result.get("versions") or {}
    summary = "; ".join([f"Isaac Sim {versions.get('isaac_sim')} (kit {versions.get('kit')})",
                         f"{len(load.get('dof_names', []))} DOF", *notes,
                         f"{warnings} warnings in the transcript"])
    return Check(id="isaac_runtime", status="fail" if problems else "pass", summary=summary,
                 diagnostics=tuple(problems))


if __name__ == "__main__":  # python -m rdsa.verify.isaac <stage folder>: the probe, as JSON
    print(json.dumps(probe("runtime", deep=True).model_dump(mode="json"), indent=1))
    sys.exit(0)
