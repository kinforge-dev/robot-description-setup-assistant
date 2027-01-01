"""The host side of the Isaac Lab check (#259): the runtime pair, the run and its judgement.

The pair is Isaac Sim ISAAC_SIM_VERSION with Isaac Lab ISAAC_LAB_VERSION (any 3.0.x), both in
the Python that ``RDSA_ISAAC_SIM_PYTHON`` names (rdsa.verify.isaac). The configuration and its
stage are copied into a private job folder, the stage digest is read there again, and the result
must name the job id and digest. The job folder is deleted afterwards.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import Runtime, identify
from rdsa.targets import Probe
from rdsa.targets.isaac import ISAAC_LAB_VERSION

from . import isaac

RUNNER = Path(__file__).with_name("isaac_lab_runner.py")
ISOLATION = 1e-4  # rad or m: how far an untouched clone may move while the other one is driven
DETERMINISM = 1e-6


# The isaaclab package's own version (28.0.0 in Lab v3.0.0) is not the release: the release is
# the VERSION file at the root of the IsaacLab checkout, beside isaaclab.sh.
_LAB_VERSION = """import importlib.metadata as m, importlib.util as u, json, pathlib
spec = u.find_spec("isaaclab")
release = None
if spec and spec.origin:
    for folder in pathlib.Path(spec.origin).resolve().parents:
        if (folder / "VERSION").is_file() and (folder / "isaaclab.sh").is_file():
            release = (folder / "VERSION").read_text().strip()
            break
print(json.dumps({"release": release, "package": m.version("isaaclab")}))"""


def lab_version(python: Path, deep: bool = True) -> str | None:
    """The Isaac Lab release beside that Python: the checkout's VERSION file, else the version
    of the isaaclab package. Capability discovery is not deep: it starts no program."""
    if os.environ.get("RDSA_ISAAC_LAB_VERSION"):  # tests with a fake runner
        return os.environ["RDSA_ISAAC_LAB_VERSION"]
    if not deep:
        return None
    try:
        found = subprocess.run([str(python), "-c", _LAB_VERSION],
                               capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if found.returncode != 0:
        return None
    try:
        answer = json.loads(found.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    return answer.get("release") or answer.get("package")


def probe(deep: bool = False) -> Probe:
    base = isaac.probe("runtime", deep)
    missing = list(base.missing)
    python = isaac.isaac_python()
    version = lab_version(python, deep) if python and python.exists() else None
    runtimes = (*base.runtimes, Runtime(name="isaac_lab", version=version))
    if python is not None and python.exists():
        if version is None and not deep:
            missing.append(Diagnostic(
                code="RUNTIME_ISAAC_LAB_UNPROBED", category="environment", severity="info",
                expected=ISAAC_LAB_VERSION,
                message="the Isaac Lab version is read from the Isaac Python when a "
                        "verification runs"))
        elif version is None:
            missing.append(Diagnostic(
                code="RUNTIME_ISAAC_LAB_MISSING", category="environment",
                expected=ISAAC_LAB_VERSION, message="Isaac Lab is not in the Isaac Sim Python",
                next_action=f"Install Isaac Lab {ISAAC_LAB_VERSION} into it; "
                            "see docs/isaac-sim.md."))
        elif not (version == ISAAC_LAB_VERSION or version.startswith(ISAAC_LAB_VERSION + ".")):
            missing.append(Diagnostic(
                code="RUNTIME_ISAAC_PAIR_MISMATCH", category="environment",
                expected=ISAAC_LAB_VERSION, observed=version,
                message=f"Isaac Lab {version} is not the pair of this configuration",
                next_action=f"Use Isaac Lab {ISAAC_LAB_VERSION}."))
    return Probe(available=not missing, runtimes=runtimes, missing=tuple(missing))


def runtime_check(folder: Path, record: dict, options) -> Check:
    found = probe(deep=True)
    if not found.available:
        return Check(id="isaac_lab_runtime", status="not_run",
                     summary="Isaac Lab did not run: " + "; ".join(
                         d.message for d in found.missing), diagnostics=found.missing)
    python = isaac.isaac_python()
    assert python is not None
    stage = folder.parent / record["usd"]["folder"]
    digest = identify(stage).digest
    job_id = uuid.uuid4().hex
    job = Path(tempfile.mkdtemp(prefix="rdsa-isaac-lab-"))
    try:
        shutil.copytree(stage, job / stage.name)
        shutil.copytree(folder, job / folder.name)
        if identify(job / stage.name).digest != digest or digest != record["usd"]["digest"]:
            return Check(id="isaac_lab_runtime", status="fail", diagnostics=(Diagnostic(
                code="ARTIFACT_CHANGED", expected=record["usd"]["digest"], observed=digest,
                message="the USD is not the one the configuration was written for"),))
        module = next((job / folder.name).glob("*_cfg.py"))
        bounded = {}
        for name, joint in record["joints"].items():
            if joint["mimic"] is None and joint["lower"] is not None and joint["upper"] is not None:
                bounded[name] = round(joint["lower"] + 0.25 * (joint["upper"] - joint["lower"]),
                                      6)
        request = {"job_id": job_id, "digest": digest, "module": str(module),
                   "steps": getattr(options, "steps", record.get("steps", 120)),
                   "input": bounded, "num_envs": 2}
        (job / "request.json").write_text(json.dumps(request, indent=1), encoding="utf-8")
        timeout = float(getattr(options, "timeout_s", 900))
        try:
            run = subprocess.run([str(python), str(RUNNER), str(job / "request.json"),
                                  str(job / "result.json")], cwd=job, capture_output=True,
                                 text=True, timeout=timeout, check=False,
                                 env={**os.environ, "PYTHONNOUSERSITE": "1"})
        except subprocess.TimeoutExpired:
            return Check(id="isaac_lab_runtime", status="unknown", diagnostics=(Diagnostic(
                code="JOB_TIMEOUT", unit="s", observed=timeout,
                message=f"Isaac Lab did not finish within {timeout:.0f} s"),))
        transcript = run.stdout + run.stderr
        isaac._keep(job, transcript)
        if not (job / "result.json").is_file():
            return Check(id="isaac_lab_runtime", status="unknown", diagnostics=(Diagnostic(
                code="JOB_NO_RESULT", observed=run.returncode, evidence=transcript[-2000:],
                message="the runner wrote no result"),))
        result = json.loads((job / "result.json").read_text(encoding="utf-8"))
        return judge(result, job_id=job_id, digest=digest, record=record,
                     transcript=transcript)
    finally:
        shutil.rmtree(job, ignore_errors=True)


def _finite(rows) -> bool:
    return all(math.isfinite(float(v)) for row in rows for v in row)


def judge(result: dict, *, job_id: str, digest: str, record: dict, transcript: str = "") -> Check:
    if result.get("job_id") != job_id or result.get("digest") != digest:
        return Check(id="isaac_lab_runtime", status="fail", diagnostics=(Diagnostic(
            code="JOB_RESULT_MISMATCH", expected={"job_id": job_id, "digest": digest},
            observed={"job_id": result.get("job_id"), "digest": result.get("digest")},
            message="the result belongs to another job or other bytes"),))
    if result.get("error"):
        return Check(id="isaac_lab_runtime", status="unknown", diagnostics=(Diagnostic(
            code="JOB_RUNNER_ERROR", evidence=result["error"][-2000:],
            message="the runner stopped with an error before it could measure"),))
    problems: list[Diagnostic] = []
    paths = result.get("prim_paths", [])
    if len(paths) != 2 or len(set(paths)) != 2:
        problems.append(Diagnostic(code="JOB_CLONES_NOT_DISTINCT", observed=paths,
                                   message="the two clones do not have two distinct prim paths"))
    want = sorted(n for n, j in record["joints"].items())
    if sorted(result.get("joint_names", [])) != want:
        problems.append(Diagnostic(code="JOINT_DOF_MISMATCH", expected=want,
                                   observed=sorted(result.get("joint_names", [])),
                                   message="Isaac Lab's joints are not the model's"))
    resets = result.get("resets") or []
    if not resets or not result.get("reset_ok", False):
        problems.append(Diagnostic(code="JOB_RESET_FAILED", message="the scene did not reset",
                                   evidence=str(result.get("reset_error"))))
    elif len(resets) >= 2 and max(abs(a - b) for x, y in zip(resets[0], resets[1], strict=True)
                                  for a, b in zip(x, y, strict=True)) > DETERMINISM:
        problems.append(Diagnostic(code="JOB_INIT_NOT_DETERMINISTIC",
                                   message="two resets gave different initial joint states"))
    names = result.get("joint_names", [])
    init = record["init_state"]["joint_pos"]
    if resets:
        for env, row in enumerate(resets[0]):
            for name, value in zip(names, row, strict=False):
                if name in init and abs(value - init[name]["value"]) > 1e-4:
                    problems.append(Diagnostic(
                        code="JOB_INIT_MISMATCH", entity=f"env_{env}/{name}",
                        expected=init[name]["value"], observed=value,
                        message=f"{name} does not start where the configuration says"))
    after = result.get("after") or []
    if not after or not _finite(after):
        problems.append(Diagnostic(code="JOINT_STATE_NONFINITE",
                                   message="the joint state after stepping is missing or "
                                           "not finite"))
    elif resets:
        still = max((abs(a - b) for a, b in zip(after[0], resets[0][0], strict=True)),
                    default=0.0)
        moved = max((abs(a - b) for a, b in zip(after[1], resets[0][1], strict=True)),
                    default=0.0)
        if still > ISOLATION:
            problems.append(Diagnostic(
                code="JOB_CLONES_NOT_ISOLATED", observed=still, expected=f"<= {ISOLATION}",
                message="the clone without input moved while the other was driven"))
        if moved <= ISOLATION and result.get("input"):
            problems.append(Diagnostic(
                code="JOB_INPUT_NO_EFFECT", observed=moved,
                message="the driven clone did not move: the actuators may not be applied"))
    for line in [line for line in transcript.splitlines() if "[Error]" in line][:10]:
        problems.append(Diagnostic(code="RUNTIME_ISAAC_SIM_ERROR", evidence=line[:500],
                                   message="Isaac Sim logged an error"))
    versions = result.get("versions") or {}
    summary = (f"Isaac Lab {versions.get('isaac_lab')} on Isaac Sim {versions.get('isaac_sim')}"
               f", 2 clones {paths}, {result.get('steps')} steps")
    return Check(id="isaac_lab_runtime", status="fail" if problems else "pass",
                 summary=summary, diagnostics=tuple(problems))
