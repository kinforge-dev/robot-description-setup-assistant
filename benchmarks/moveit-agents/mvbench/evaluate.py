"""Evaluate one submission: freeze it, observe it in a fresh Jazzy container, judge it.

    python3 -m mvbench evaluate --spec SPEC.json --submission OUTPUT_DIR --out DIR

The submission is copied to DIR/frozen and hashed first; only that copy is mounted, read-only,
into a container started for this evaluation alone, with no network. The container's work is
observation (ros/observe.py); the judgement (judge.py) runs here.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from . import judge, scenarios
from .truth import Truth

HERE = Path(__file__).resolve().parent
IMAGE = "mvbench-eval:local"


def tree_digest(folder: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        if p.is_file() and not p.is_symlink():
            h.update(str(p.relative_to(folder)).encode() + b"\0")
            h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def plan_for(spec: dict[str, Any], stages: list[str], screenshot: bool = True,
             scen: dict[str, Any] | None = None) -> dict[str, Any]:
    t = Truth(spec)
    home = {k: v for k, v in t.home().items() if k != "finger_left_joint"}
    return {"submission": "/sub", "work": "/work", "stages": stages, "home": home,
            "screenshot": screenshot, "scenarios": scen,
            "execute": scenarios.execution(spec, scen) if scen else None}


def evaluate(spec: dict[str, Any], submission: Path, out: Path, image: str = IMAGE,
             stages: tuple[str, ...] = ("build", "init"), timeout_s: int = 3600,
             scen: dict[str, Any] | None = None) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    frozen = out / "frozen"
    if frozen.exists():
        shutil.rmtree(frozen)
    shutil.copytree(submission, frozen, symlinks=True)
    digest = tree_digest(frozen)
    (out / "plan.json").write_text(json.dumps(plan_for(spec, list(stages), scen=scen), indent=1))
    obs = out / "observations"
    if obs.exists():
        shutil.rmtree(obs)
    obs.mkdir()
    t0 = time.time()
    cmd = ["docker", "run", "--rm", "--network", "none",
           "-v", f"{frozen.resolve()}:/sub:ro",
           "-v", f"{(out / 'plan.json').resolve()}:/plan.json:ro",
           "-v", f"{obs.resolve()}:/out", "-v", f"{(HERE / 'ros').resolve()}:/mv:ro",
           image, "bash", "-c", "mkdir -p /work && python3 /mv/observe.py /plan.json /out"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
    (out / "observer.log").write_text(proc.stdout + proc.stderr)
    if tree_digest(frozen) != digest:
        raise RuntimeError("the frozen submission changed during the evaluation")
    if not (obs / "observations.json").is_file():
        verdict = {"schema": "mvbench-verdict-1", "level": spec["level"],
                   "infrastructure_error": f"observer exit {proc.returncode}: "
                                           f"{(proc.stdout + proc.stderr)[-2000:]}"}
    else:
        verdict = judge.judge(spec, frozen, obs, scen)
    verdict["submission_sha256"] = digest
    verdict["observe_seconds"] = round(time.time() - t0, 1)
    gates = verdict.get("gates", {})
    verdict["passed_gates"] = sorted(k for k, v in gates.items() if v["status"] == "pass")
    # success: every mandatory gate passes; a weighted score never stands in for one
    need = ["L5"] if spec["level"] == "L5" else [str(k) for k in range(1, 9)]
    verdict["mandatory_gates"] = need
    verdict["success"] = all(gates.get(k, {}).get("status") == "pass" for k in need)
    (out / "verdict.json").write_text(json.dumps(verdict, indent=1, default=str))
    return verdict
