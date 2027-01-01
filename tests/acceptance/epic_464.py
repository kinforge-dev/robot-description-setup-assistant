#!/usr/bin/env python3
"""The exit test of the architecture epic #464: the whole agent journey on one redistributable
robot, and the reports that must tell its failures apart.

    python3 tests/acceptance/epic_464.py OUT [--before CHECKOUT]

OUT must not exist. Needs the MCP extra (pip install './rdsa[mcp]'); MuJoCo
(rdsa/requirements-sim.txt) for the wrong-pose sample, which is otherwise not_run, or a failure
where RDSA_REQUIRE_MUJOCO is set. It writes:

- OUT/journey: the demo arm and parallel-jaw gripper of tools/demo_robot.py (an adapter, an
  off-axis tool frame, a moving and a mimic finger, and one mesh unit left out on purpose),
  authored over a real stdio MCP connection with the workflow tools of #473 and #477:
  plan without writing, pause at the missing unit, two writers racing on the draft (one is
  refused), a new server process, resume with the answer, two approvals, one model exported to
  three targets with the verification that can run here (#474), the plan run again from the
  CLI with nothing rewritten, and the handover of #475 bound to those artifacts and reports.
- OUT/samples: a passing handover and four deliberately failing ones, each with its own
  outcome: a report on bytes changed after it was made (stale artifact), a report of another
  model revision, a wrong pose (the adapter turned 90 degrees, found by the frozen oracle in
  MuJoCo) and an absent runtime.
- OUT/pre-migration: a project and a recipe recorded by RDSA before the epic (3309835,
  rdsa/test/fixtures/pre-464), reopened and approved again with the same identities, and the
  recipe replayed from the CLI to the model revision it had then.
- With --before, a checkout of RDSA from before the epic (git worktree add CHECKOUT 3309835):
  the journey's project, written by this version, opened by that one in a new process, with
  the same component identities. That is the rollback of docs/epic-464.md.
- OUT/summary.json: every claim, its evidence and its outcome, and no path outside OUT.

Exits 0 if every claim holds, 1 otherwise. The ROS build and launch lane, the paired TF and
MuJoCo gate, plugin conformance and the agent benchmark run in their own CI jobs; see
docs/epic-464.md.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "rdsa"), str(ROOT / "tools"), str(HERE),
                str(ROOT / "tests" / "runtime_gate")]

import authored_robot as A  # noqa: E402
import demo_robot  # noqa: E402

CATALOG = ROOT / "rdsa_parts" / "catalog.yaml"
PRE = ROOT / "rdsa" / "test" / "fixtures" / "pre-464"
TARGETS = [{"target": "ros2_description", "verify": ["generated"]},
           {"target": "urdf_bundle", "verify": ["static"]},
           {"target": "gltf_scene", "verify": ["generated"]}]


def env() -> dict[str, str]:
    return dict(os.environ, PYTHONPATH=os.pathsep.join(
        [str(ROOT / "rdsa"), os.environ.get("PYTHONPATH", "")]))


def request(source: Path) -> dict[str, Any]:
    """The #474 export request: author, approve, resolve once, export to every target."""
    before = [
        {"id": "create", "operation": "create_draft",
         "arguments": {"project": "demo", "id": "demo", "title": "Demo robot"}},
        {"id": "gen_arm", "operation": "draft_generate", "after": ["create"], "arguments": {
            "project": "demo", "expected_revision": 1, "id": "demo_arm",
            "generator": "dh_table", "file": "arm/dh.csv", "base": A.ZERO}},
        {"id": "gen_jaws", "operation": "draft_generate", "arguments": {
            "project": "demo", "expected_revision": {"$from": "gen_arm.revision"},
            "id": "demo_jaws", "generator": "parallel_jaws", "file": "gripper/jaws.yaml"}},
        {"id": "bind", "operation": "edit_draft", "arguments": {
            "project": "demo", "expected_revision": {"$from": "gen_jaws.revision"},
            "edits": A.binding_edits(source)}},
        {"id": "approve_arm", "operation": "finalize_draft", "after": ["bind"],
         "arguments": {"project": "demo", "component": "demo_arm", "folder": "arm"}},
        {"id": "approve_jaws", "operation": "finalize_draft", "after": ["approve_arm"],
         "arguments": {"project": "demo", "component": "demo_jaws", "folder": "gripper"}},
    ]
    resolve = {"spec": {"id": "demo_cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": {"$from": "approve_arm.handle"}},
         "transform": A.ZERO},
        {"id": "gripper", "source": {"kind": "local",
                                     "handle": {"$from": "approve_jaws.handle"}},
         "parent": {"instance": "arm", "frame": "flange"}, "transform": A.ZERO}]}}
    return {"before": before, "resolve": resolve, "policy": "all", "targets": TARGETS}


class Claims:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.outcomes: dict[str, str] = {}  # sample: what tells it apart

    def check(self, claim: str, ok: bool, evidence: Any = None) -> bool:
        self.rows.append({"claim": claim, "outcome": "pass" if ok else "fail",
                          "evidence": evidence})
        print(("PASS " if ok else f"FAIL ({evidence}) ") + claim, file=sys.stderr)
        return ok

    def not_run(self, claim: str, reason: str) -> None:
        self.rows.append({"claim": claim, "outcome": "not_run", "evidence": reason})
        print(f"NOT RUN {claim}: {reason}", file=sys.stderr)


def server(source: Path, out: Path) -> Any:
    from mcp.client.stdio import StdioServerParameters

    return StdioServerParameters(
        command=sys.executable, args=["-m", "rdsa.mcp", "--catalog-file", str(CATALOG),
                                      "--input", str(source), "--output", str(out)],
        cwd=str(ROOT / "rdsa"), env=env())


def connection(params: Any, calls: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """One client process, one server process: each call's structured answer."""
    import anyio
    from mcp import Client as McpClient

    async def run() -> list[dict[str, Any]]:
        async with McpClient(params) as session:
            return [(await session.call_tool(n, a)).structured_content for n, a in calls]

    return anyio.run(run)


def race(source: Path, out: Path, revision: int) -> list[dict[str, Any]]:
    """Two writers, each its own server process, answer the same question on the same
    revision at once."""
    answers: list[dict[str, Any]] = []
    edit = {"project": "demo", "expected_revision": revision,
            "edits": [{"op": "set", "path": A.WITHHELD, "value": "mm"}]}

    def one() -> None:
        answers.extend(connection(server(source, out), [("edit_draft", edit)]))

    threads = [threading.Thread(target=one) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return answers


def journey(out: Path, claims: Claims) -> dict[str, Any]:
    from rdsa.api import Client
    from rdsa.contracts.evidence import identify

    source, work = out / "source", out / "work"
    demo_robot.write(source)
    work.mkdir()
    params = server(source, work)
    planned, = connection(params, [("plan_workflow", {"name": "demo",
                                                       "exports": request(source)})])
    claims.check("planning writes nothing", planned["status"] == "ok"
                 and not any(work.iterdir()), planned["summary"])
    plan = planned["result"]["plan_document"]
    (out / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    asked, = connection(params, [("run_workflow", {"name": "demo", "plan": plan})])
    claims.check("the run pauses at the unit left out, before any approval",
                 asked["status"] == "needs_input" and asked["needs"]["field"] == A.WITHHELD
                 and asked["result"]["next"]["step"] == "approve_arm", asked["summary"])
    head = Client([CATALOG], source, work).call("open_draft", {"project": "demo"})
    raced = race(source, work, head.result.revision)
    codes = sorted(d["code"] for a in raced for d in a.get("diagnostics") or [])
    claims.check("of two writers on one revision exactly one is accepted",
                 sorted(a["status"] for a in raced) == ["blocked", "ok"]
                 and "PROJECT_REVISION_CONFLICT" in codes, codes)
    status, done, approvals = connection(server(source, work), [
        ("workflow_status", {"name": "demo"}),
        ("run_workflow", {"name": "demo", "answers": {A.WITHHELD: "mm"}}),
        ("list_approvals", {"project": "demo"})])
    claims.check("a new server takes the plan up by its name",
                 status["result"]["state"] == "awaiting_input", status["summary"])
    result = done["result"] or {}
    targets = result.get("targets", {})
    claims.check("the resumed plan completes", done["status"] == "ok"
                 and result.get("state") == "completed", done["summary"])
    states = {g: t["state"] for g, t in targets.items()}
    claims.check("every target is exported and verified",
                 states == {t["target"]: "verified" for t in TARGETS}, states)
    revisions = {t["artifact"]["model_revision"] for t in targets.values()}
    claims.check("every artifact carries one model revision", len(revisions) == 1,
                 sorted(revisions))
    claims.check("every artifact names its producer",
                 all(t["artifact"].get("producer") for t in targets.values()),
                 {g: (t["artifact"].get("producer") or {}).get("exporter")
                  for g, t in targets.items()})
    current = approvals["result"]["approvals"]
    claims.check("both approvals are stored and current",
                 sorted(a["component"] for a in current if a["current"])
                 == ["demo_arm", "demo_jaws"], [(a["component"], a["current"]) for a in current])
    digests = {g: t["artifact"]["digest"] for g, t in targets.items()}
    for g, t in targets.items():
        claims.check(f"{g} on disk is the digest reported",
                     identify(work / t["artifact"]["path"]).digest == digests[g], digests[g])
    again = subprocess.run([sys.executable, "-m", "rdsa.cli", "--catalog-file", str(CATALOG),
                            "--input", str(source), "--output", str(work), "workflow",
                            str(out / "plan.json")], capture_output=True, text=True, env=env(),
                           cwd=out, check=False)
    rerun = json.loads(again.stdout) if again.stdout.strip() else {}
    re_targets = rerun.get("targets", {})
    claims.check("the CLI runs the plan again and rewrites nothing",
                 again.returncode == 0 and {g: t["artifact"]["digest"]
                                            for g, t in re_targets.items()} == digests,
                 again.stderr[-400:] if again.returncode else "exit 0")
    return {"source": source, "work": work, "targets": targets, "approvals": current,
            "plan": plan, "revision": next(iter(revisions)), "result": result}


def handover_of(made: dict[str, Any], reports: list[tuple[str, Any]], folder: Path,
                extra: list[tuple[str, Any]] = (), oracles: list[Any] = ()) -> Any:
    """The #475 handover of the journey's artifacts, written to folder."""
    from rdsa.contracts.evidence import Producer, digest_of, identify
    from rdsa.handover.engineering import Made, Workflow, bind, write_evidence
    from rdsa.handover.render import write

    client = made["client"]
    resolved = client.call("resolve_assembly", {"spec": made["spec"]})
    model = client.context.resolution(resolved.result.handle).model
    artifacts = []
    for g, t in made["targets"].items():
        a = t["artifact"]
        artifacts.append(Made(
            target=g, artifact=a["identity"] if "identity" in a
            else identify(made["work"] / a["path"]),
            producer=Producer.model_validate(a["producer"]) if a.get("producer") else None,
            model_revision=a["model_revision"], location=f"work/{a['path']}"))
    every = [*reports, *extra]
    bundle = bind(model, artifacts=artifacts, reports=every, approvals=made["approvals"],
                  oracles=oracles,
                  workflow=Workflow(id="demo", kind="export",
                                    plan_sha256=digest_of(made["plan"]),
                                    steps=tuple(s["id"] for s in made["plan"]["steps"])),
                  reproduce=("python3 tests/acceptance/epic_464.py OUT",),
                  title="demo cell handover", mode="redacted",
                  private=(str(made["work"].parent),))
    write(bundle, folder, private=(str(made["work"].parent),))
    write_evidence(bundle, folder, every, private=(str(made["work"].parent),))
    return bundle


def samples(out: Path, made: dict[str, Any], claims: Claims) -> None:
    from rdsa.api import Client
    from rdsa.contracts.evidence import identify

    client = Client([CATALOG], made["source"], made["work"])
    reports: list[tuple[str, Any]] = []
    for g, t in made["targets"].items():
        for level in next(x["verify"] for x in TARGETS if x["target"] == g):
            found = client.call("verify_artifact", {
                "path": t["artifact"]["path"], "expected_digest": t["artifact"]["digest"],
                "target": g, "level": level})
            reports.append((f"verify-{g}-{level}.json", found.result))
    handles = {c: client.call("finalize_draft", {"project": "demo", "component": c,
                                                 "folder": f}).result.handle
               for c, f in (("demo_arm", "arm"), ("demo_jaws", "gripper"))}
    made["client"] = client
    made["spec"] = {"id": "demo_cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": handles["demo_arm"]},
         "transform": A.ZERO},
        {"id": "gripper", "source": {"kind": "local", "handle": handles["demo_jaws"]},
         "parent": {"instance": "arm", "frame": "flange"}, "transform": A.ZERO}]}
    passing = handover_of(made, reports, out / "passing")
    e = passing.engineering
    stages = {s.id: s.status for s in e.stages}
    claims.check("passing: every report applies and the stages that ran pass",
                 all(r.applies for r in e.evidence) and stages.get("static") == "pass",
                 stages)
    claims.check("passing: a runtime that did not run is not a pass",
                 stages.get("runtime") == "not_run" and e.status != "pass", e.status)

    # A stale artifact: the bundle changed after it was verified.
    bundle = made["work"] / made["targets"]["urdf_bundle"]["artifact"]["path"]
    copy = out / "stale-work"
    shutil.copytree(made["work"], copy, ignore=shutil.ignore_patterns(".rdsa-*"))
    changed = dict(made, work=copy, targets=json.loads(json.dumps(made["targets"])))
    root = copy / bundle.relative_to(made["work"])
    victim = next(iter(sorted(root.rglob("*.urdf"))))
    victim.write_text(victim.read_text().replace("<robot", "<!-- edited -->\n<robot", 1))
    now = identify(root)
    a = changed["targets"]["urdf_bundle"]["artifact"]
    a.update(digest=now.digest, identity=now)
    stale = handover_of(changed, reports, out / "stale-artifact").engineering
    why = {r.report: [d.code for d in r.why_not] for r in stale.evidence if not r.applies}
    claims.check("stale artifact: the report on the old bytes is listed, never counted",
                 any("REPORT_STALE_BYTES" in c for c in why.values()), why)
    claims.outcomes["stale-artifact"] = f"{stale.status}: REPORT_STALE_BYTES"

    # A report of another model revision.
    other = next(r for label, r in reports if label.startswith("verify-ros2_description"))
    from rdsa.contracts.evidence import report

    moved = report(other.level, other.subject.model_copy(update={
        "model_revision": "sha256:" + "9" * 64}), other.producer, other.checks, other.required,
        other.runtimes)  # the same bytes, checked as part of another model
    mismatched = handover_of(made, [], out / "mismatched-revision",
                             [("verify-other-revision.json", moved)]).engineering
    why = {r.report: [d.code for d in r.why_not] for r in mismatched.evidence}
    claims.check("mismatched revision: the report is refused as evidence",
                 any("REPORT_STALE_REVISION" in c for c in why.values()), why)
    claims.outcomes["mismatched-revision"] = f"{mismatched.status}: REPORT_STALE_REVISION"

    # An absent runtime: the gate of #316 planned against the frozen oracle, with neither TF
    # nor MuJoCo there to observe the journey's exports.
    from rdsa.verify import runtime_gate

    oracle = runtime_gate.load_oracle(ROOT / "tests" / "runtime_gate" / "oracles" /
                                      "demo_cell.json")
    gate = runtime_gate.evaluate(oracle, [
        runtime_gate.not_run("tf", "no ROS here"),
        runtime_gate.not_run("mujoco", "no MuJoCo here")], subject={
        "fixture": oracle.fixture, "model_revision": made["revision"],
        "artifacts": {g: t["artifact"]["digest"] for g, t in made["targets"].items()}})
    handed = handover_of(made, reports, out / "absent-runtime", [("gate.json", gate)],
                         [oracle.data]).engineering
    stages = {s.id: s.status for s in handed.stages}
    claims.check("absent runtime: not_run, never pass",
                 gate["status"] == "not_run" and handed.status == "not_run"
                 and stages.get("runtime") == "not_run",
                 {"gate": gate["status"], "handover": handed.status, "stages": stages})
    handed = {"status": handed.status}
    claims.outcomes["absent-runtime"] = f"{handed['status']}: no runtime observed"
    import importlib.util

    missing = [m for m in ("mujoco", "trimesh") if importlib.util.find_spec(m) is None]
    if missing:  # the wrong pose is found by exporting to MJCF and observing it in MuJoCo
        if os.environ.get("RDSA_REQUIRE_MUJOCO"):
            claims.check("wrong pose: the simulator extras are installed", False,
                         f"RDSA_REQUIRE_MUJOCO is set, but {', '.join(missing)} is missing")
        else:
            claims.not_run("wrong pose: found by the oracle",
                           f"{', '.join(missing)} is not installed "
                           "(pip install -r rdsa/requirements-sim.txt)")
        return
    import run_gate

    wrong = out / "wrong-pose"
    run_gate.main([str(wrong), "--without", "tf", "--fault", "wrong_yaw"])
    gate = json.loads((wrong / "gate.json").read_text())
    handed = json.loads((wrong / "handover" / "handover.json").read_text())["engineering"]
    codes = sorted({f["code"] for f in handed["findings"]})
    claims.check("wrong pose: the gate fails and the handover names the frame",
                 gate["status"] == "fail" and handed["status"] == "fail"
                 and "FRAME_ORIENTATION_MISMATCH" in codes, codes)
    claims.outcomes["wrong-pose"] = f"{handed['status']}: FRAME_ORIENTATION_MISMATCH"


def pre_migration(out: Path, claims: Claims) -> None:
    from rdsa.api import Client

    expected = json.loads((PRE / "expected.json").read_text())
    source, work, replayed = out / "source", out / "work", out / "replayed"
    demo_robot.write(source)
    shutil.copytree(PRE / "work", work)
    replayed.mkdir()
    client = Client([CATALOG], source, work)
    opened = client.call("open_draft", {"project": "demo"})
    claims.check("a project written before the epic opens", opened.status == "ok",
                 opened.summary)
    for component, folder in (("demo_arm", "arm"), ("demo_jaws", "gripper")):
        final = client.call("finalize_draft", {"project": "demo", "component": component,
                                               "folder": folder})
        claims.check(f"{component}: the same identity as before the epic, approved now",
                     final.status == "ok"
                     and final.result.identity == expected["identities"][component]
                     and final.result.current is True, final.summary)
    done = subprocess.run([sys.executable, "-m", "rdsa.cli", "--catalog-file", str(CATALOG),
                           "--input", str(source), "--output", str(replayed), "replay",
                           str(PRE / "recipe.json")], capture_output=True, text=True,
                          env=env(), cwd=out, check=False)
    answer = json.loads(done.stdout) if done.stdout.strip() else {}
    sources = (answer.get("result") or answer).get("sources") or {}
    claims.check("the recipe recorded before the epic replays to the same model revision",
                 done.returncode == 0
                 and sources.get("model_revision") == expected["model_revision"],
                 {"exit": done.returncode, "model_revision": sources.get("model_revision"),
                  "expected": expected["model_revision"]})


ROLLBACK = """
import json, sys
from pathlib import Path
old, source, work = (Path(a) for a in sys.argv[1:4])
sys.path.insert(0, str(old / "rdsa"))
from rdsa.api import Client
client = Client([old / "rdsa_parts" / "catalog.yaml"], source, work)
found = {"open": client.call("open_draft", {"project": "demo"}).status}
for component, folder in (("demo_arm", "arm"), ("demo_jaws", "gripper")):
    answer = client.call("finalize_draft", {"project": "demo", "component": component,
                                            "folder": folder})
    found[component] = answer.result.identity if answer.result else answer.summary
print(json.dumps(found))
"""


def rollback(out: Path, before: Path, made: dict[str, Any], claims: Claims) -> None:
    """The journey's project, written by this version, opened by the version before the epic.
    The copy keeps the original untouched; identities are compared with this version's."""
    work = out / "work"
    shutil.copytree(made["work"], work)
    done = subprocess.run([sys.executable, "-I", "-c", ROLLBACK, str(before.resolve()),
                           str(made["source"]), str(work)], capture_output=True, text=True,
                          cwd=out, check=False)
    seen = json.loads(done.stdout.strip().splitlines()[-1]) if done.stdout.strip() else {}
    client = made["client"]
    now = {c: client.call("finalize_draft", {"project": "demo", "component": c,
                                             "folder": f}).result.identity
           for c, f in (("demo_arm", "arm"), ("demo_jaws", "gripper"))}
    claims.check("the version before the epic opens this project with the same identities",
                 done.returncode == 0 and seen.get("open") == "ok"
                 and all(seen.get(c) == i for c, i in now.items()),
                 seen or done.stderr[-400:])


def main(out: Path, before: Path | None = None) -> int:
    out = out.resolve()
    if out.exists():
        raise SystemExit(f"{out} exists")
    out.mkdir(parents=True)
    claims = Claims()
    made = journey(out / "journey", claims)
    samples(out / "samples", made, claims)
    (out / "pre-migration").mkdir()
    pre_migration(out / "pre-migration", claims)
    if before is not None:
        (out / "rollback").mkdir()
        rollback(out / "rollback", before, made, claims)
    if len(claims.outcomes) == 4:
        claims.check("the four failing samples have four different outcomes",
                     len(set(claims.outcomes.values())) == 4, claims.outcomes)
    text = json.dumps({"epic": 464, "claims": claims.rows, "samples": claims.outcomes},
                      indent=2, default=str) + "\n"
    (out / "summary.json").write_text(text.replace(str(out), "OUT"))
    failed = [r["claim"] for r in claims.rows if r["outcome"] == "fail"]
    print(json.dumps({"passed": sum(r["outcome"] == "pass" for r in claims.rows),
                      "not_run": sum(r["outcome"] == "not_run" for r in claims.rows),
                      "failed": failed}))
    return 1 if failed else 0


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--before", type=Path, help="A checkout of RDSA from before the epic")
    options = parser.parse_args()
    raise SystemExit(main(options.out, options.before))
