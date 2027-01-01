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

from . import ARMS, ROUTES
from .cases import REPO, Case, sha256
from .score import tree_digest

DESCRIPTION_PACKAGES = ("ur_description", "robotiq_description", "rdsa_parts")


def _share_dirs() -> list[Path]:
    return [Path(p) / "share" for p in os.environ.get("AMENT_PREFIX_PATH", "").split(os.pathsep)
            if p]


CONTAINER_CLIS = ("docker", "podman", "nerdctl")
# Set for the agent by --no-containers: each engine's client then finds no daemon, so an
# agent cannot reach an image of the operator's that has ROS or a simulator (#491).
NO_CONTAINERS = {"DOCKER_HOST": "unix:///nonexistent/rdsa-bench-no-containers.sock",
                 "CONTAINER_HOST": "unix:///nonexistent/rdsa-bench-no-containers.sock",
                 "CONTAINERD_ADDRESS": "/nonexistent/rdsa-bench-no-containers.sock"}


def containers(env: dict[str, str] | None = None) -> list[str]:
    """The container engines whose client reaches a daemon with the agent's environment. An
    agent allowed to run commands can build or simulate in any image there."""
    env = {**os.environ, **(env or {})}
    found = []
    for cli in CONTAINER_CLIS:
        path = shutil.which(cli, path=env.get("PATH"))
        if path is None:
            continue
        try:
            done = subprocess.run([path, "version"], env=env, capture_output=True,
                                  timeout=20, check=False)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode == 0:
            found.append(cli)
    return found


def runtimes(env: dict[str, str] | None = None) -> dict[str, Any]:
    """What this machine offers the agent, with the agent's environment. Recorded with every
    trial: two runs pair only when they saw the same."""
    shares = _share_dirs()
    found = {name: any((s / name / "package.xml").is_file() for s in shares)
             for name in DESCRIPTION_PACKAGES}
    return {"ros2": shutil.which("ros2") is not None, "colcon": shutil.which("colcon") is not None,
            "xacro": shutil.which("xacro") is not None,
            "mujoco": importlib.util.find_spec("mujoco") is not None,
            "ros_description_packages": all(found.values()),
            "containers": containers(env)}


def catalog_digest(files: list[Path]) -> str:
    """The catalog the agent can reach: the catalog files given, else the package.xml of each
    installed description package (its version)."""
    h = hashlib.sha256()
    paths = files or sorted(s / n / "package.xml" for s in _share_dirs()
                            for n in DESCRIPTION_PACKAGES if (s / n / "package.xml").is_file())
    for path in paths:
        h.update(path.name.encode() + b" " + sha256(path).encode() + b"\n")
    return h.hexdigest()


def mcp_config(arm: str, workspace: Path, record: Path, catalog: list[Path],
               route: str = "all") -> dict[str, Any]:
    if arm == "baseline":
        return {"mcpServers": {}}
    args = ["-m", "rdsa.mcp", "--input", str(workspace / "inputs"), "--output",
            str(workspace / "output"), "--record-replies", str(record)]
    for file in catalog:
        args += ["--catalog-file", str(file)]
    for tool in ROUTES[route]:
        args += ["--hide-tool", tool]
    return {"mcpServers": {"rdsa": {"command": sys.executable, "args": args,
                                    "env": {"PYTHONPATH": str(REPO / "rdsa")}}}}


# What the MCP arm's server must offer, so that a trial tests RDSA and not an agent that was
# told RDSA can do nothing here (#437): the authoring route of #300 and its two packages.
NEEDED_TOOLS = ("inspect_geometry", "create_draft", "draft_generate", "edit_draft",
                "draft_questions", "finalize_draft", "resolve_assembly", "export_model",
                "verify_artifact")
NEEDED_TARGETS = ("ros2_description", "urdf_bundle")


def server_problems(reply: dict[str, Any]) -> list[str]:
    """Why a get_capabilities reply leaves RDSA unable to do the cases' work; empty if able."""
    result = reply.get("result") or {}
    problems = []
    if not (result.get("catalog") or {}).get("available"):
        problems.append("no catalog: resolve_assembly fails (#451); pass --catalog-file")
    tools = set(result.get("tools") or [])
    problems += [f"tool {t} missing" for t in NEEDED_TOOLS if t not in tools]
    exportable = {t.get("id") for t in result.get("targets") or []
                  if (t.get("export") or {}).get("available")}
    problems += [f"target {t} cannot export" for t in NEEDED_TARGETS if t not in exportable]
    if not (result.get("workspace") or {}).get("writable"):
        problems.append("the output folder is not writable")
    return problems


def check_server(catalog: list[Path], timeout_s: int = 120) -> dict[str, Any]:
    """Start the MCP arm's server as a trial would, in an empty workspace of its own, and
    record what get_capabilities says: whether RDSA can do the work, what it lacks, and the
    targets it can export. Raises if the server does not answer at all."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="rdsa-preflight-") as scratch:
        workspace = Path(scratch)
        (workspace / "inputs").mkdir()
        (workspace / "output").mkdir()
        server = mcp_config("mcp", workspace, workspace / "replies.jsonl", catalog)
        server = server["mcpServers"]["rdsa"]
        server["args"] = [a for a in server["args"] if a != "--record-replies"
                          and a != str(workspace / "replies.jsonl")]
        done = subprocess.run([sys.executable, str(Path(__file__).parents[1] / "preflight.py"),
                               json.dumps(server)], capture_output=True, text=True,
                              timeout=timeout_s, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"the MCP server did not answer get_capabilities: "
                           f"{done.stderr.strip()[-500:]}")
    return server_state(json.loads(done.stdout))


def server_state(reply: dict[str, Any]) -> dict[str, Any]:
    """What a trial records of a get_capabilities reply."""
    result = reply.get("result") or {}
    problems = server_problems(reply)
    return {"ready": not problems, "problems": problems,
            "summary": reply.get("summary"),
            "catalog_parts": (result.get("catalog") or {}).get("parts"),
            "exportable": sorted(t.get("id") for t in result.get("targets") or []
                                 if (t.get("export") or {}).get("available")),
            "diagnostics": sorted({f"{d.get('severity')}:{d.get('code')}"
                                   for d in reply.get("diagnostics") or []})}


def prepare(case: Case, workspace: Path) -> None:
    (workspace / "inputs").mkdir(parents=True)
    (workspace / "output").mkdir()
    generator = (case.data.get("inputs") or {}).get("generator")
    if generator:
        subprocess.run([sys.executable, str(REPO / generator), str(workspace / "inputs")],
                       check=True, capture_output=True)


def _lines(text: str) -> list[dict[str, Any]]:
    """The JSON objects of a JSON-lines output, such as Claude Code's
    --output-format stream-json; other lines are skipped."""
    found = []
    for line in text.splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            found.append(value)
    return found


def result_object(text: str) -> dict[str, Any] | None:
    """The agent's result as one JSON object: the whole output (--output-format json), or the
    last line of type "result" (--output-format stream-json)."""
    try:
        whole = json.loads(text)
    except json.JSONDecodeError:
        whole = None
    if isinstance(whole, dict):
        return whole
    results = [v for v in _lines(text) if v.get("type") == "result"]
    return results[-1] if results else None


MCP_PREFIX = "mcp__rdsa__"


def tool_calls(text: str) -> list[dict[str, Any]]:
    """Each tool call of a stream-json output, in order, with its arguments."""
    calls = []
    for value in _lines(text):
        message = value.get("message") if value.get("type") == "assistant" else None
        for block in (message or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                calls.append({"name": block.get("name"), "input": block.get("input")})
    return calls


# Where a case's answers are written: the expected frames and bodies, the oracles they come
# from and the programs that wrote the inputs. An agent that runs a command can read any of
# them, with or without RDSA (#507); a trial records each call that names one.
ANSWER_KEY = ("mcp-agents", "authored_reference", "tests/acceptance", "expectations.py")


def answer_key_reads(case: Case, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tool calls whose arguments name where the case's answers are: their place in the
    order and the names they matched, not the arguments, which can hold the operator's
    paths."""
    inputs = case.data.get("inputs") or {}
    # A program by its file name, or as a search pattern: demo_robot.py or demo_robot*, not
    # a robot the agent named demo_robot.
    programs = {Path(n).name: re.compile(re.escape(Path(n).stem) + r"(\.py|\*)")
                for n in [inputs.get("generator"), *inputs.get("uses", [])] if n}
    found = []
    for i, call in enumerate(calls):
        text = json.dumps(call.get("input"))
        hits = sorted({n for n in ANSWER_KEY if n in text}
                      | {n for n, pattern in programs.items() if pattern.search(text)})
        if hits:
            found.append({"call": i, "tool": call.get("name"), "names": hits})
    return found


def call_counts(calls: list[dict[str, Any]], streamed: bool) -> dict[str, Any] | None:
    """Tool names and how often each was called: RDSA's apart from the agent's own tools.
    None when the output had no stream to count from."""
    if not streamed:
        return None
    rdsa: dict[str, int] = {}
    other: dict[str, int] = {}
    for call in calls:
        name = str(call["name"])
        into = rdsa if name.startswith(MCP_PREFIX) else other
        key = name.removeprefix(MCP_PREFIX)
        into[key] = into.get(key, 0) + 1
    return {"total": len(calls), "rdsa": dict(sorted(rdsa.items())),
            "other": dict(sorted(other.items()))}


def final_answer(text: str) -> dict[str, Any] | None:
    """The last JSON object of the reply: in a ```json block, or the reply itself as JSON.
    A reply wrapped by the agent's CLI as {"result": "..."} is unwrapped first."""
    whole = result_object(text)
    if whole is not None:
        if isinstance(whole.get("result"), str):
            text = whole["result"]
        elif "outcome" in whole:
            return whole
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


# Claude Code arguments that leave out what the operator installed for themselves: user
# settings, with the plugins they enable and the MCP servers those bring, and every skill and
# slash command. Both arms get them. In pairs 11-15 on a Mac, two MCP trials called a plugin's
# memory tool although --strict-mcp-config was given, and every trial listed 17 plugins (#546).
CLAUDE_CODE_ISOLATED = ("--setting-sources", "project,local", "--disable-slash-commands")


def agent_setup(text: str) -> dict[str, Any] | None:
    """What an init event says of the agent's own setup that changes how it works: its output
    style and permission mode. In pairs 16-20 leaving the operator's settings out also left out
    their Concise output style, and both arms wrote about a third more (#548)."""
    for value in _lines(text):
        if value.get("type") == "system" and value.get("subtype") == "init":
            return {k: value.get(k) for k in ("output_style", "permissionMode")}
    return None


def agent_plugins(text: str) -> list[str] | None:
    """The plugins a stream-json output's init event lists, less those built into Claude Code;
    None without an init event."""
    for value in _lines(text):
        if value.get("type") == "system" and value.get("subtype") == "init":
            return sorted(str(p.get("name")) for p in value.get("plugins") or []
                          if isinstance(p, dict) and p.get("path") != "builtin")
    return None


def usage_of(text: str) -> dict[str, Any] | None:
    """Tokens and models from an agent's JSON result, as Claude Code prints it with
    --output-format json or stream-json; None for other agents."""
    whole = result_object(text)
    if whole is None or "usage" not in whole:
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
        env: dict[str, str] | None = None, server: dict[str, Any] | None = None,
        route: str = "all", args: tuple[str, ...] = ()) -> Path:
    """One trial. server is check_server's answer, recorded for the MCP arm; an MCP trial
    without one, or with one that is not ready, is refused before anything runs. route names
    the tools the MCP arm's server keeps from the agent (ROUTES). args go after the command's
    own, such as CLAUDE_CODE_ISOLATED."""
    if arm not in ARMS:
        raise ValueError(f"arm must be one of {ARMS}")
    if route not in ROUTES or (arm == "baseline" and route != "all"):
        raise ValueError(f"route must be one of {sorted(ROUTES)}, and all for the baseline")
    extra = {k: v.format(model=model) for k, v in (env or {}).items()}
    have = runtimes(extra)
    wrong = [r for r in case.absent if have.get(r)]
    if wrong:
        raise RuntimeError(f"{case.id} must run where {', '.join(wrong)} is not installed")
    if case.absent and have["containers"]:
        raise RuntimeError(f"{case.id} must run where {', '.join(case.absent)} cannot be "
                           f"reached, but the agent can start containers with "
                           f"{', '.join(have['containers'])}: pass --no-containers")
    if arm == "mcp" and not (server or {}).get("ready"):
        why = "; ".join((server or {}).get("problems") or ["the server was not checked"])
        raise RuntimeError(f"the MCP arm's server cannot do the cases' work: {why}")
    name = f"{arm}-{repeat}" if route == "all" else f"{arm}-{route}-{repeat}"
    trial_dir = folder / case.id / name
    if REPO.resolve() in [trial_dir.resolve(), *trial_dir.resolve().parents]:
        raise RuntimeError(f"{trial_dir} is inside the checkout {REPO}, where the agent finds "
                           "the cases' answers next to its inputs: put --out elsewhere")
    if trial_dir.exists():
        raise FileExistsError(f"{trial_dir} exists: trials are never overwritten")
    workspace = trial_dir / "workspace"
    prepare(case, workspace)
    prompt = case.full_prompt()
    prompt_file = trial_dir / "prompt.md"
    prompt_file.write_text(prompt, encoding="utf-8")
    config = trial_dir / "mcp.json"
    config.write_text(json.dumps(mcp_config(arm, workspace, trial_dir / "replies.jsonl",
                                            catalog, route), indent=2), encoding="utf-8")
    values = {"prompt": prompt, "prompt_file": prompt_file, "workspace": workspace,
              "mcp_config": config, "model": model}
    argv = [part.format(**values) for part in shlex.split(command)] + list(args)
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
    calls = tool_calls(out)
    if calls:  # with their arguments, which can name the operator's paths: local only
        (trial_dir / "tool_calls.jsonl").write_text(
            "".join(json.dumps(c, sort_keys=True) + "\n" for c in calls), encoding="utf-8")
    streamed = any(v.get("type") == "assistant" for v in _lines(out))
    record = {
        "benchmark": "rdsa-mcp-agents", "id": f"{case.id}/{name}", "case": case.id,
        "arm": arm, "repeat": repeat, "synthetic": False, "mcp_route": route,
        "case_set": {"version": int(case.folder.parent.name[1:]), "digest": digest},
        "agent": {"name": agent, "model": model},
        "conditions": {"catalog_digest": catalog_digest(catalog),
                       "inputs_digest": tree_digest(workspace / "inputs"),
                       "prompt_digest": hashlib.sha256(prompt.encode()).hexdigest(),
                       "time_budget_s": time_budget_s, "runtimes": have,
                       "case_set_digest": digest, "agent_env": extra,
                       "agent_args": list(args),
                       **({"mcp_server": server} if arm == "mcp" else {})},
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "elapsed_s": elapsed, "timed_out": timed_out, "exit_code": code,
        "infrastructure_error": infra, "retries": 0, "manual_edits": 0,
        "answer": final_answer(out), "usage": usage_of(out),
        "tool_calls": call_counts(calls, streamed),
        "agent_plugins": agent_plugins(out), "agent_setup": agent_setup(out),
        "rdsa_replies": reply_statuses(trial_dir / "replies.jsonl") if arm == "mcp" else None,
        "answer_key_reads": answer_key_reads(case, calls) if streamed else None,
        "output_digest": tree_digest(workspace / "output")}
    (trial_dir / "trial.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return trial_dir


def reply_statuses(path: Path) -> dict[str, int] | None:
    """How many of RDSA's replies had each status: ok, needs_input, blocked or error. A reply
    that is not ok is a failed or refused call the agent had to act on (#477). None if the
    server recorded nothing."""
    if not path.is_file():
        return None
    found: dict[str, int] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            status = str((json.loads(line).get("reply") or {}).get("status"))
        except (ValueError, AttributeError):
            status = "unreadable"
        found[status] = found.get(status, 0) + 1
    return found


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
        "manual_edits", "answer", "usage", "tool_calls", "answer_key_reads", "output_digest",
        "mcp_route", "rdsa_replies", "agent_plugins", "agent_setup")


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
