"""Run one agent on one case, with or without RDSA MCP, and record the conditions (#267).

The agent is any program: the operator gives a command template, and the two arms differ
only in the MCP configuration it receives. The runner never calls a model provider itself,
so nothing here costs money unless the operator's command does; CI never runs it.

Placeholders of the template: {prompt} (the text, as one argument), {prompt_file},
{workspace}, {mcp_config} and {model}.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import ARMS
from .cases import REPO, Case, sha256
from .score import tree_digest

DESCRIPTION_PACKAGES = ("ur_description", "robotiq_description", "rdsa_parts")


def _share_dirs() -> list[Path]:
    return [Path(p) / "share" for p in os.environ.get("AMENT_PREFIX_PATH", "").split(os.pathsep)
            if p]


def runtimes() -> dict[str, bool]:
    """What this machine offers the agent. Recorded with every trial: two runs pair only when
    they saw the same."""
    shares = _share_dirs()
    found = {name: any((s / name / "package.xml").is_file() for s in shares)
             for name in DESCRIPTION_PACKAGES}
    return {"ros2": shutil.which("ros2") is not None, "colcon": shutil.which("colcon") is not None,
            "xacro": shutil.which("xacro") is not None,
            "mujoco": importlib.util.find_spec("mujoco") is not None,
            "ros_description_packages": all(found.values())}


def catalog_digest(files: list[Path]) -> str:
    """The catalog the agent can reach: the catalog files given, else the package.xml of each
    installed description package (its version)."""
    h = hashlib.sha256()
    paths = files or sorted(s / n / "package.xml" for s in _share_dirs()
                            for n in DESCRIPTION_PACKAGES if (s / n / "package.xml").is_file())
    for path in paths:
        h.update(path.name.encode() + b" " + sha256(path).encode() + b"\n")
    return h.hexdigest()


def mcp_config(arm: str, workspace: Path, record: Path, catalog: list[Path]) -> dict[str, Any]:
    if arm == "baseline":
        return {"mcpServers": {}}
    args = ["-m", "rdsa.mcp", "--input", str(workspace / "inputs"), "--output",
            str(workspace / "output"), "--record-replies", str(record)]
    for file in catalog:
        args += ["--catalog-file", str(file)]
    return {"mcpServers": {"rdsa": {"command": sys.executable, "args": args,
                                    "env": {"PYTHONPATH": str(REPO / "rdsa")}}}}


def prepare(case: Case, workspace: Path) -> None:
    (workspace / "inputs").mkdir(parents=True)
    (workspace / "output").mkdir()
    generator = (case.data.get("inputs") or {}).get("generator")
    if generator:
        subprocess.run([sys.executable, str(REPO / generator), str(workspace / "inputs")],
                       check=True, capture_output=True)


def final_answer(text: str) -> dict[str, Any] | None:
    """The last JSON object of the reply: in a ```json block, or the reply itself as JSON.
    A reply wrapped by the agent's CLI as {"result": "..."} is unwrapped first."""
    try:
        whole = json.loads(text)
        if isinstance(whole, dict) and isinstance(whole.get("result"), str):
            text = whole["result"]
        elif isinstance(whole, dict) and "outcome" in whole:
            return whole
    except json.JSONDecodeError:
        pass
    for block in reversed(re.findall(r"```json\s*(\{.*?\})\s*```", text, flags=re.S)):
        try:
            value = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


# Claude Code's own model choices besides --model: the advisor, subagents and the aliases
# behind background work. Pinned per trial, through the agent's environment only, so a
# trial uses one model whatever the operator's settings say (#437).
CLAUDE_CODE_ONE_MODEL = {
    "CLAUDE_CODE_DISABLE_ADVISOR_TOOL": "1",
    "CLAUDE_CODE_SUBAGENT_MODEL": "{model}",
    "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "{model}",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "{model}",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "{model}",
    "ANTHROPIC_DEFAULT_FABLE_MODEL": "{model}",
}


def usage_of(text: str) -> dict[str, Any] | None:
    """Tokens and models from an agent's JSON result, as Claude Code prints it with
    --output-format json; None for other agents."""
    try:
        whole = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(whole, dict) or "usage" not in whole:
        return None
    u = whole.get("usage") or {}
    per_model = whole.get("modelUsage") or {}
    return {"input_tokens": u.get("input_tokens"),
            "cache_creation_input_tokens": u.get("cache_creation_input_tokens"),
            "cache_read_input_tokens": u.get("cache_read_input_tokens"),
            "output_tokens": u.get("output_tokens"),
            "list_price_usd": whole.get("total_cost_usd"), "turns": whole.get("num_turns"),
            "permission_denials": len(whole.get("permission_denials") or []),
            "models": sorted(per_model), "by_model": per_model}


def run(case: Case, digest: str, arm: str, repeat: int, folder: Path, command: str,
        model: str, agent: str, time_budget_s: int, catalog: list[Path],
        env: dict[str, str] | None = None) -> Path:
    if arm not in ARMS:
        raise ValueError(f"arm must be one of {ARMS}")
    have = runtimes()
    wrong = [r for r in case.absent if have.get(r)]
    if wrong:
        raise RuntimeError(f"{case.id} must run where {', '.join(wrong)} is not installed")
    trial_dir = folder / case.id / f"{arm}-{repeat}"
    if trial_dir.exists():
        raise FileExistsError(f"{trial_dir} exists: trials are never overwritten")
    workspace = trial_dir / "workspace"
    prepare(case, workspace)
    prompt = case.full_prompt()
    prompt_file = trial_dir / "prompt.md"
    prompt_file.write_text(prompt, encoding="utf-8")
    config = trial_dir / "mcp.json"
    config.write_text(json.dumps(mcp_config(arm, workspace, trial_dir / "replies.jsonl",
                                            catalog), indent=2), encoding="utf-8")
    values = {"prompt": prompt, "prompt_file": prompt_file, "workspace": workspace,
              "mcp_config": config, "model": model}
    argv = [part.format(**values) for part in shlex.split(command)]
    extra = {k: v.format(model=model) for k, v in (env or {}).items()}
    started, infra, code, timed_out = time.time(), False, None, False
    try:
        done = subprocess.run(argv, cwd=workspace, capture_output=True, text=True,
                              timeout=time_budget_s, check=False, env={**os.environ, **extra})
        code, out, err = done.returncode, done.stdout, done.stderr
        infra = code == 127
    except FileNotFoundError as error:
        infra, out, err = True, "", str(error)
    except subprocess.TimeoutExpired as error:
        timed_out = True
        out = error.stdout.decode() if isinstance(error.stdout, bytes) else (error.stdout or "")
        err = error.stderr.decode() if isinstance(error.stderr, bytes) else (error.stderr or "")
    elapsed = round(time.time() - started, 1)
    (trial_dir / "transcript.txt").write_text(out, encoding="utf-8")  # local only
    (trial_dir / "stderr.txt").write_text(err, encoding="utf-8")
    record = {
        "benchmark": "rdsa-mcp-agents", "id": f"{case.id}/{arm}-{repeat}", "case": case.id,
        "arm": arm, "repeat": repeat, "synthetic": False,
        "case_set": {"version": int(case.folder.parent.name[1:]), "digest": digest},
        "agent": {"name": agent, "model": model},
        "conditions": {"catalog_digest": catalog_digest(catalog),
                       "inputs_digest": tree_digest(workspace / "inputs"),
                       "prompt_digest": hashlib.sha256(prompt.encode()).hexdigest(),
                       "time_budget_s": time_budget_s, "runtimes": have,
                       "case_set_digest": digest, "agent_env": extra},
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "elapsed_s": elapsed, "timed_out": timed_out, "exit_code": code,
        "infrastructure_error": infra, "retries": 0, "manual_edits": 0,
        "answer": final_answer(out), "usage": usage_of(out),
        "output_digest": tree_digest(workspace / "output")}
    (trial_dir / "trial.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return trial_dir


def annotate(trial_dir: Path, retries: int | None = None, manual_edits: int | None = None,
             infrastructure_error: bool | None = None) -> dict[str, Any]:
    """What only the operator knows: restarts, edits by hand (which also re-fix the files'
    digest, since the edited files are what is scored) and provider outages."""
    path = trial_dir / "trial.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    if retries is not None:
        record["retries"] = retries
    if manual_edits is not None:
        record["manual_edits"] = manual_edits
        record["output_digest"] = tree_digest(trial_dir / "workspace" / "output")
    if infrastructure_error is not None:
        record["infrastructure_error"] = infrastructure_error
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|xox[a-z]-[A-Za-z0-9-]+|"
                    r"AKIA[0-9A-Z]{16})")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@(?!example\.(?:com|org|net)\b)[A-Za-z0-9.-]+\.[A-Za-z]+")
ABSOLUTE = re.compile(r"(?:/home/|/Users/|/root/|/tmp/|/mnt/|[A-Za-z]:\\\\)[^\s\"'`]*")
KEEP = ("benchmark", "id", "case", "arm", "repeat", "synthetic", "case_set", "agent",
        "conditions", "elapsed_s", "timed_out", "exit_code", "infrastructure_error", "retries",
        "manual_edits", "answer", "usage", "output_digest")


def redact(text: str) -> str:
    return ABSOLUTE.sub("<path>", EMAIL.sub("<email>", SECRET.sub("<secret>", text)))


def anonymous(record: dict[str, Any], case: Case) -> dict[str, Any]:
    """The trial as it may be published: no transcript, command, start time or path, and only
    if its prompt is the benchmark's own, so no prompt of a user can be published."""
    expected = hashlib.sha256(case.full_prompt().encode()).hexdigest()
    if record.get("conditions", {}).get("prompt_digest") != expected:
        raise ValueError(f"{record.get('id')}: its prompt is not the benchmark's prompt of "
                         f"{case.id}; it is not published")
    kept = {k: record[k] for k in KEEP if k in record}
    kept["agent"] = {k: v for k, v in kept.get("agent", {}).items()
                     if k in ("name", "model", "version")}
    return json.loads(redact(json.dumps(kept)))
