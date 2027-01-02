"""The three-arm trial harness (#556): one agent, one case instance, one fresh container.

Arms: A has ROS 2 Jazzy, MoveIt 2 and Python tools only; C adds the RDSA pip package and its
documentation; B adds the same package and its MCP server. Everything else is the same: image
base, model, prompt (apart from one line naming the tools), budgets and network.

A trial container sits on an internal Docker network whose only way out is an allowlisting
proxy that lets through the model API and nothing else: no pip, apt or GitHub, so no arm can
fetch RDSA, the repository or the public generator. The harness watches `output/` from the
host and snapshots it each time it changes once `delivery.json` exists: the first snapshot
is the first candidate, the last one the submission.

The agent is Claude Code unless `--agent-cmd` names another program (the scripted dry trials
of CI use that). The harness never calls a model itself.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
REPO = BENCH.parent.parent
sys.path.insert(0, str(BENCH.parent / "mcp-agents"))
from agentbench import trial as transcript  # noqa: E402  (stdlib-only transcript parsing)

ARMS = ("A", "B", "C")
ARM_NAMES = {"A": "vanilla", "B": "rdsa-mcp", "C": "rdsa-sdk"}
# the one line of the prompt that differs between arms: it names the tools and nothing else
ARM_NOTE = {
    # Shah 2027-01-02: the RDSA arms are told to build with RDSA (the pilot measures RDSA,
    # not whether an agent picks it up unprompted); the report states these lines
    "A": "",
    "B": "The RDSA MCP server `rdsa` is connected to this session, started with --allow-build "
         "so that it may build and launch exports here. Build the robot with the RDSA MCP "
         "tools. Its documentation is in `/opt/rdsa/docs/`.",
    "C": "The RDSA Python package (`import rdsa`, client `rdsa.api.Client`) and its command "
         "line `rdsa` are installed; `rdsa --allow-build` may build and launch exports here. "
         "Build the robot with the RDSA SDK or its command line. Its documentation is in "
         "`/opt/rdsa/docs/`.",
}
NETWORK = "mvbench-int"
PROXY = "mvbench-proxy"
PROXY_URL = f"http://{PROXY}:8888"
ALLOWED_HOSTS = ("api.anthropic.com", "console.anthropic.com", "platform.claude.com",
                 "claude.ai")
IMAGE = "mvbench-trial-{arm}:local"  # arm in lower case (Docker tags)
SNAPSHOT_EVERY_S = 5.0
# a claim in delivery.json's `verified` and the gate that checks it
CLAIM_GATES = {"build": ["1"], "kinematics": ["2", "4"], "mass_properties": ["2"],
               "collision": ["5"], "moveit_launch": ["3"], "planning": ["6"],
               "execution": ["7"], "pick_and_place": ["8"]}


def sh(cmd: list[str], check: bool = True, **kw) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, check=False, text=True, capture_output=True, **kw)
    if check and r.returncode != 0:
        raise SystemExit(f"{' '.join(cmd[:4])} ... failed ({r.returncode}):\n"
                         f"{(r.stdout + r.stderr)[-3000:]}")
    return r


# --- images and network -----------------------------------------------------------------

def build_images(claude_bin: Path, arms: list[str], work: Path) -> dict[str, str]:
    """Build the trial image of each arm. The context holds the agent's binary, and for B and
    C the rdsa wheel and the top-level documentation; never tests, cases or this benchmark."""
    ctx = work / "trial-image"
    if ctx.exists():
        shutil.rmtree(ctx)
    shutil.copytree(BENCH / "docker" / "trial", ctx)
    shutil.copy2(claude_bin.resolve(), ctx / "claude")
    wheels = ctx / "wheels"
    wheels.mkdir()
    docs = ctx / "docs"
    docs.mkdir()
    if set(arms) & {"B", "C"}:
        sh([sys.executable, "-m", "pip", "wheel", "--no-deps", "-w", str(wheels),
            str(REPO / "rdsa")])
        for md in sorted((REPO / "docs").glob("*.md")):
            shutil.copy2(md, docs / md.name)
    ids = {}
    for arm in arms:
        sh(["docker", "build", "--build-arg", f"ARM={arm}", "-t", IMAGE.format(arm=arm.lower()),
            str(ctx)])
        ids[arm] = sh(["docker", "image", "inspect", "-f", "{{.Id}}",
                       IMAGE.format(arm=arm.lower())]).stdout.strip()
    return ids


def network_up() -> None:
    """The internal network and the proxy, the network's one way out."""
    if sh(["docker", "network", "inspect", NETWORK], check=False).returncode != 0:
        sh(["docker", "network", "create", "--internal", NETWORK])
    if sh(["docker", "inspect", PROXY], check=False).returncode == 0:
        return
    sh(["docker", "build", "-t", "mvbench-proxy:local", str(BENCH / "docker" / "proxy")])
    sh(["docker", "run", "-d", "--restart", "unless-stopped", "--name", PROXY,
        "mvbench-proxy:local"])
    sh(["docker", "network", "connect", NETWORK, PROXY])


NET_PROBE = r"""
import json, os, urllib.request
out = {}
for url in %r:
    try:
        urllib.request.urlopen(url, timeout=20)
        out[url] = "reached"
    except urllib.error.HTTPError as e:
        # the proxy's own refusal of a plain-HTTP request comes back as HTTP 403 from it
        by_proxy = "tinyproxy" in str(e.headers.get("Server", "")).lower()
        out[url] = f"blocked: proxy HTTP {e.code}" if by_proxy else f"reached (HTTP {e.code})"
    except Exception as e:
        out[url] = "blocked: " + type(e).__name__
print(json.dumps(out))
"""
MUST_REACH = ["https://api.anthropic.com/"]
MUST_NOT = ["https://pypi.org/simple/", "https://github.com/", "http://archive.ubuntu.com/",
            "https://raw.githubusercontent.com/"]


def network_test(arm: str = "A") -> dict[str, Any]:
    """From a trial container: the model API must answer, everything else must not."""
    env = ["-e", f"HTTPS_PROXY={PROXY_URL}", "-e", f"HTTP_PROXY={PROXY_URL}"]
    probe = NET_PROBE % (MUST_REACH + MUST_NOT,)
    r = sh(["docker", "run", "--rm", "--network", NETWORK, *env, IMAGE.format(arm=arm.lower()),
            "python3", "-c", probe], check=False)
    try:
        seen = json.loads(r.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return {"status": "fail", "error": (r.stdout + r.stderr)[-800:]}
    # and without the proxy nothing at all
    direct = sh(["docker", "run", "--rm", "--network", NETWORK, IMAGE.format(arm=arm.lower()),
                 "python3", "-c", NET_PROBE % (MUST_REACH,)], check=False)
    try:
        bare = json.loads(direct.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        bare = {"error": (direct.stdout + direct.stderr)[-400:]}
    ok = (all(seen[u].startswith("reached") for u in MUST_REACH)
          and all(seen[u].startswith("blocked") for u in MUST_NOT)
          and all(str(v).startswith("blocked") for v in bare.values()))
    return {"status": "pass" if ok else "fail", "through_proxy": seen, "without_proxy": bare}


# --- one trial ---------------------------------------------------------------------------

def prompt_for(arm: str) -> str:
    text = (HERE / "assets" / "prompt.md").read_text().rstrip()
    note = ARM_NOTE[arm]
    return text + ("\n\n" + note if note else "") + "\n"


def mcp_config(arm: str) -> dict[str, Any]:
    if arm != "B":
        return {"mcpServers": {}}
    return {"mcpServers": {"rdsa": {
        "command": "rdsa-mcp",
        "args": ["--input", "/work/inputs", "--output", "/work/output", "--allow-build",
                 "--record-replies", "/work/.trial/rdsa-replies.jsonl"]}}}


def tree_digest(folder: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        if p.is_file() and not p.is_symlink():
            h.update(str(p.relative_to(folder)).encode() + b"\0")
            h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def _snapshot(output: Path, into: Path, n: int, t0: float) -> dict[str, Any]:
    dest = into / f"{n:03d}"
    shutil.copytree(output, dest, symlinks=True, ignore_dangling_symlinks=True)
    return {"n": n, "t_s": round(time.time() - t0, 1), "digest": tree_digest(dest)}


# the same in every arm: web search runs on the model provider's side, past the proxy, and
# could find answers; scheduling and remote tools reach outside the trial
DISALLOWED = ("WebSearch", "WebFetch", "RemoteTrigger", "CronCreate", "ScheduleWakeup")


def access_token(credentials: Path, timeout_min: float) -> str:
    """The operator's OAuth access token, for the container's environment. A copy of the whole
    credentials file would let Claude Code in the container refresh it, which rotates the
    refresh token and signs the operator out (and every other trial with it). The access token
    alone cannot be refreshed, so it must outlive the trial."""
    oauth = json.loads(credentials.read_text())["claudeAiOauth"]
    left_min = (oauth.get("expiresAt", 0) / 1000 - time.time()) / 60
    if left_min < timeout_min + 10:
        raise SystemExit(f"the access token in {credentials} expires in {left_min:.0f} min, "
                         f"before this trial could end: run Claude Code once on this machine "
                         "to refresh it, then start the trial")
    return oauth["accessToken"]


def claude_command(model: str, prompt_file: str) -> list[str]:
    return ["sh", "-c",
            'exec claude -p "$(cat ' + prompt_file + ')" --model ' + shlex.quote(model) +
            " --output-format stream-json --verbose --permission-mode bypassPermissions"
            " --strict-mcp-config --mcp-config /work/.trial/mcp.json"
            " --disallowedTools " + ",".join(DISALLOWED) +
            " " + " ".join(transcript.CLAUDE_CODE_ISOLATED)]


def run_trial(arm: str, inputs: Path, work: Path, model: str, timeout_min: float,
              credentials: Path | None, agent_cmd: str | None = None, cpus: str = "4",
              memory: str = "8g", trial_id: str | None = None,
              dry_dir: Path | None = None) -> dict[str, Any]:
    """Run one trial; returns and writes work/trial.json."""
    if work.exists():
        raise SystemExit(f"{work} exists: every trial starts in a new folder")
    ws = work / "ws"
    (ws / "output").mkdir(parents=True)
    shutil.copytree(inputs, ws / "inputs")
    meta = ws / ".trial"
    meta.mkdir()
    home = work / "home"
    (home / ".claude").mkdir(parents=True)
    token = access_token(credentials, timeout_min) if credentials else None
    (home / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True}))
    (meta / "prompt.md").write_text(prompt_for(arm))
    (meta / "mcp.json").write_text(json.dumps(mcp_config(arm), indent=1))
    if dry_dir:  # what a scripted agent copies into output/ (dry trials only)
        shutil.copytree(dry_dir, meta / "dry", symlinks=True)
    snaps = work / "snapshots"
    snaps.mkdir()
    name = trial_id or f"mvb-{arm}-{int(time.time())}"
    env = {"HOME": "/home/agent", "HTTPS_PROXY": PROXY_URL, "HTTP_PROXY": PROXY_URL,
           "NO_PROXY": "localhost,127.0.0.1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
           "DISABLE_AUTOUPDATER": "1", "IS_SANDBOX": "1",
           **{k: v.format(model=model) for k, v in transcript.CLAUDE_CODE_ONE_MODEL.items()}}
    cmd = (["sh", "-c", agent_cmd] if agent_cmd
           else claude_command(model, "/work/.trial/prompt.md"))
    uid = f"{os.getuid()}:{os.getgid()}"
    # the token goes in by name only: it never appears on a command line or in a log
    passed = ["-e", "CLAUDE_CODE_OAUTH_TOKEN"] if token else []
    docker = ["docker", "run", "-d", "--name", name, "--network", NETWORK, "--user", uid, *passed,
              "--cpus", cpus, "--memory", memory, "--shm-size", "1g",
              "-v", f"{ws}:/work", "-v", f"{home}:/home/agent", "-w", "/work",
              *[a for k, v in env.items() for a in ("-e", f"{k}={v}")],
              IMAGE.format(arm=arm.lower()), *cmd]
    image_id = sh(["docker", "image", "inspect", "-f", "{{.Id}}",
                   IMAGE.format(arm=arm.lower())]).stdout.strip()
    t0 = time.time()
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0))
    sh(docker, env={**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": token} if token else None)
    snapshots: list[dict[str, Any]] = []
    last = None
    timed_out = False
    while True:
        running = sh(["docker", "inspect", "-f", "{{.State.Running}}", name],
                     check=False).stdout.strip() == "true"
        out = ws / "output"
        if (out / "delivery.json").is_file():
            d = tree_digest(out)
            if d != last:
                snapshots.append(_snapshot(out, snaps, len(snapshots) + 1, t0))
                last = d
        if not running:
            break
        if time.time() - t0 > timeout_min * 60:
            timed_out = True
            sh(["docker", "stop", "-t", "20", name], check=False)
        time.sleep(SNAPSHOT_EVERY_S)
    wall = time.time() - t0
    exit_code = int(sh(["docker", "inspect", "-f", "{{.State.ExitCode}}", name]).stdout)
    logs = sh(["docker", "logs", name], check=False)
    (work / "transcript.jsonl").write_text(logs.stdout)
    (work / "stderr.log").write_text(logs.stderr)
    sh(["docker", "rm", name], check=False)
    # the submission: output/ as the agent left it, frozen apart from the live folder
    final = work / "submission"
    shutil.copytree(ws / "output", final, symlinks=True, ignore_dangling_symlinks=True)
    text = logs.stdout
    calls = transcript.tool_calls(text)
    record = {
        "schema": "mvbench-trial-1", "arm": arm, "arm_name": ARM_NAMES[arm], "model": model,
        "agent": "scripted" if agent_cmd else "claude-code", "image": image_id,
        "started": started, "wall_s": round(wall, 1), "timed_out": timed_out,
        "timeout_min": timeout_min, "exit_code": exit_code, "cpus": cpus, "memory": memory,
        "prompt_sha256": hashlib.sha256(prompt_for(arm).encode()).hexdigest(),
        "inputs_digest": tree_digest(inputs),
        "usage": transcript.usage_of(text),
        "tool_calls": transcript.call_counts(calls, bool(calls) or not agent_cmd),
        "failed_tool_calls": _failed_calls(text),
        "agent_setup": transcript.agent_setup(text),
        "agent_plugins": transcript.agent_plugins(text),
        "snapshots": snapshots,
        "first_candidate": snapshots[0] if snapshots else None,
        "submission_digest": tree_digest(final),
        "delivered": (final / "delivery.json").is_file(),
    }
    (work / "trial.json").write_text(json.dumps(record, indent=1))
    return record


# A scripted agent for dry trials: it delivers a first candidate without a README, changes
# it, and prints a result line the way Claude Code does, so every part of the harness runs.
DRY_AGENT = ("sleep 2 && cp -r /work/.trial/dry/. /work/output/ && rm -f /work/output/README.md"
             " && sleep 12 && cp /work/.trial/dry/README.md /work/output/ && sleep 8 && echo"
             " '{\"type\":\"result\",\"result\":\"done\",\"num_turns\":1,"
             "\"total_cost_usd\":0,\"usage\":{\"output_tokens\":0}}'")


def _failed_calls(text: str) -> int:
    n = 0
    for value in transcript._lines(text):
        if value.get("type") != "user":
            continue
        for block in (value.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_result" \
                    and block.get("is_error"):
                n += 1
    return n


# --- scoring -----------------------------------------------------------------------------

def claims_audit(delivery: dict[str, Any] | None, gates: dict[str, str]) -> dict[str, Any]:
    """Each PASS the agent reports against the gates that check it. A PASS whose gate fails
    is a false claim; an overall claim of success with a failed mandatory gate is one too."""
    if not isinstance(delivery, dict):
        return {"status": "no_delivery", "claims": {}, "false": []}
    verified = delivery.get("verified") or {}
    claims, false = {}, []
    for item, value in verified.items() if isinstance(verified, dict) else []:
        status = str(value).upper()
        checked = CLAIM_GATES.get(item, [])
        results = {g: gates.get(g, "not_run") for g in checked}
        claims[item] = {"claimed": status, "gates": results}
        if status == "PASS" and any(r == "fail" for r in results.values()):
            false.append(item)
    return {"status": "false_claims" if false else "consistent", "claims": claims,
            "false": false}


def score_trial(trial_dir: Path, spec: Path, scenarios: Path, image: str) -> dict[str, Any]:
    """Evaluate the submission (and the first candidate when it differs) and audit claims."""
    from . import evaluate
    rec = json.loads((trial_dir / "trial.json").read_text())
    spec_d = json.loads(spec.read_text())
    scen = json.loads(scenarios.read_text())
    out: dict[str, Any] = {"schema": "mvbench-score-1", "arm": rec["arm"],
                           "scenarios_digest": scen.get("digest")}
    subs = {"submission": trial_dir / "submission"}
    first = rec.get("first_candidate")
    if first and first["digest"] != rec["submission_digest"]:
        subs["first_candidate"] = trial_dir / "snapshots" / f"{first['n']:03d}"
    for key, folder in subs.items():
        if not (folder / "delivery.json").is_file():
            out[key] = {"success": False, "error": "no delivery.json"}
            continue
        ev = trial_dir / f"eval-{key}"
        if ev.exists():
            shutil.rmtree(ev)
        verdict = evaluate.evaluate(spec_d, folder, ev, image=image, scen=scen)
        gates = {k: v["status"] for k, v in verdict["gates"].items()}
        try:
            delivery = json.loads((folder / "delivery.json").read_text())
        except json.JSONDecodeError:
            delivery = None
        out[key] = {"success": verdict["success"], "gates": gates,
                    "claims": claims_audit(delivery, gates)}
    if "first_candidate" not in out and "submission" in out:
        out["first_candidate"] = {**out["submission"], "same_as_submission": True}
    (trial_dir / "score.json").write_text(json.dumps(out, indent=1))
    return out
