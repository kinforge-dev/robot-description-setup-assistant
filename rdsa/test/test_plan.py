"""Stale evidence and selective reruns (#314). Needs no ROS.

A mutation matrix over two cells that share one tool: cell A is the fixture arm of
test_changes.py, cell B another arm with its own meshes and the same tool meshes. Each job's
value is computed from the model itself, so every plan is checked against a forced full
recompute: a reused job must give the value it gave before, and every job whose value changed
must be scheduled.
"""
from __future__ import annotations

import math

import pytest
from rdsa.changes import compare_models
from rdsa.changes.mechanical import _fk_joints
from rdsa.changes.plan import (
    Dependency,
    Graph,
    History,
    Job,
    Node,
    accept,
    all_links,
    frame_reads,
    graph,
    inputs_of,
    load_history,
    model_graph,
    plan,
    record,
)
from rdsa.contracts.diagnostics import Check
from rdsa.contracts.evidence import ArtifactIdentity, Subject, digest_of, producer, report
from rdsa.export import kinematics as fk
from rdsa.resolve import read_urdf
from test_changes import HOME, SPACER, digests, edited, urdf

CELLS = ("cell_a/", "cell_b/")
SHARED = "meshes/collision/palm.stl"


def cell_b_text() -> str:
    text = urdf(edited(joint_3=((0, 0, 0.6), (0, 0, 0), (0, 1, 0))))
    return text.replace('filename="meshes/visual/link_', 'filename="arm_b/visual/link_') \
        .replace('filename="meshes/collision/link_', 'filename="arm_b/collision/link_')


class World:
    """The inputs of both cells, which a test mutates."""

    def __init__(self) -> None:
        self.text = {"cell_a/": urdf(), "cell_b/": cell_b_text()}
        self.meshes: dict[str, str | None] = {}
        for text in self.text.values():
            self.meshes.update(digests(text))
        self.runtimes = {"ros2": "jazzy", "mujoco": "3.3.0"}
        self.tolerance = 1e-6
        self.docs = "sha256:docs-1"
        self.incomplete = False

    def model(self, cell: str):
        return read_urdf(self.text[cell], digests=dict(self.meshes))

    def artifact(self, cell: str) -> str:
        return digest_of({"urdf": self.text[cell], "meshes": sorted(
            (k, v) for k, v in self.meshes.items() if k in self.text[cell])})

    def graph(self) -> Graph:
        extra = [Node(key=f"runtime:{k}", kind="runtime", identities={"content": v})
                 for k, v in self.runtimes.items()]
        extra += [Node(key="tolerance:pose", kind="tolerance",
                       identities={"content": digest_of(self.tolerance)}),
                  Node(key="file:docs/README.md", kind="file",
                       identities={"content": self.docs})]
        extra += [Node(key=f"artifact:{c}ros2", kind="artifact",
                       identities={"content": self.artifact(c)}) for c in CELLS]
        return graph(*(model_graph(self.model(c), c) for c in CELLS), nodes=extra,
                     complete=not self.incomplete)

    def jobs(self) -> list[Job]:
        found = []
        for c in CELLS:
            m = self.model(c)
            pose_deps = (Dependency(key="tolerance:pose", aspect="content"),
                         Dependency(key="runtime:ros2", aspect="content"))
            found += [
                Job(id=f"{c}pose_tcp", kind="runtime", reads=frame_reads(m, "tcp", c) +
                    pose_deps),
                Job(id=f"{c}pose_flange", kind="runtime", reads=frame_reads(m, "flange", c) +
                    pose_deps),
                Job(id=f"{c}collision", kind="computation",
                    reads=all_links(m, ("collision", "kinematics"), c)),
                Job(id=f"{c}dynamics", kind="runtime",
                    reads=all_links(m, ("dynamics",), c) +
                    (Dependency(key="runtime:mujoco", aspect="content"),)),
                Job(id=f"{c}build", kind="build", artifact=f"artifact:{c}ros2",
                    reads=(Dependency(key="runtime:ros2", aspect="content"),)),
            ]
        found.append(Job(id="docs", kind="docs",
                         reads=(Dependency(key="file:docs/README.md", aspect="content"),)))
        return found

    def value(self, job: str) -> str:
        """What the job finds, computed from the inputs as they are now."""
        if job == "docs":
            return self.docs
        cell, _, name = job.partition("/")
        cell += "/"
        m = self.model(cell)
        joints = _fk_joints(m)
        if name.startswith("pose_"):
            link = name.removeprefix("pose_")
            pose = fk.link_pose(joints, link, HOME)
            return digest_of([[round(v, 9) for v in pose.xyz], [round(v, 9) for v in pose.quat],
                              self.tolerance, self.runtimes["ros2"]])
        if name == "collision":
            return digest_of([(link.name, [g.model_dump(mode="json") for g in link.geometry
                                           if g.role == "collision"],
                               [round(v, 9) for v in fk.link_pose(joints, link.name).xyz])
                              for link in m.links if link.name != "world"])
        if name == "dynamics":
            return digest_of([[link.inertial.model_dump(mode="json") if link.inertial else None
                               for link in m.links], self.runtimes["mujoco"]])
        return self.artifact(cell)


def delivered(world: World, job: Job) -> dict:
    """For a job about delivered bytes: their digest and a passing report about them."""
    if not job.artifact:
        return {}
    digest = world.artifact(job.id.split("/")[0] + "/")
    return {"artifact": digest, "report": report(
        "build", Subject(artifact=ArtifactIdentity(kind="file", digest=digest, files=1,
                                                   bytes=1)),
        producer("ros2_description", "jazzy", "rdsa/1"),
        [Check(id="colcon_build", status="pass")], ["colcon_build"])}


def run(world: World, history: History, **options) -> tuple[History, object]:
    """Plan, then run what the plan says, checking each reuse against a full recompute."""
    g, jobs = world.graph(), {j.id: j for j in world.jobs()}
    p = plan(g, jobs.values(), history, **options)
    for d in p.decisions:
        value = world.value(d.job)
        if d.action == "reuse":
            old = next(r for r in history.records if r.sequence == d.reuse)
            assert old.value == value, f"{d.job} was reused but its value changed"
            continue
        job = jobs[d.job]
        extra = delivered(world, job)
        history, problems = accept(history, p, d.job, input_key=d.input_key, status="pass",
                                   value=value, inputs=inputs_of(g, job), **extra)
        assert problems == []
    return history, p


def reran(p) -> set[str]:
    return {d.job for d in p.decisions if d.action != "reuse"}


@pytest.fixture
def baseline():
    world = World()
    history, first = run(world, History())
    assert first.counts == {"reuse": 0, "rerun": 0, "run": 11}
    history, again = run(world, history)
    assert again.counts["reuse"] == 11 and again.avoided == 11
    return world, history


# The matrix ---------------------------------------------------------------------------------


def test_a_15_mm_mount_change_schedules_the_tcp_and_downstream_checks(baseline):
    world, history = baseline
    before = world.model("cell_a/")
    world.text["cell_a/"] = urdf(edited(palm_joint=((0, 0, SPACER + 0.015), (0, 0, 0), None)))
    diff = compare_models(before, world.model("cell_a/"))
    _, p = run(world, history, diffs={"cell_a/": diff})
    assert reran(p) == {"cell_a/pose_tcp", "cell_a/collision", "cell_a/build"}
    assert p.avoided == 8 and p.to_run == {"build": 1, "computation": 1, "runtime": 1}
    [reason] = [r for r in p.decision("cell_a/pose_tcp").reasons]
    assert reason.code == "INPUT_CHANGED" and reason.change == "JOINT_ORIGIN_MOVED"
    assert reason.path == ("cell_a/link:tcp@kinematics", "cell_a/joint:tcp_joint@kinematics",
                           "cell_a/link:palm@kinematics", "cell_a/joint:palm_joint@kinematics")


def test_a_changed_shared_mesh_identifies_both_consumers(baseline):
    world, history = baseline
    world.meshes[SHARED] = "e" * 64  # same address, size and time; other bytes
    _, p = run(world, history)
    assert reran(p) == {"cell_a/collision", "cell_b/collision", "cell_a/build", "cell_b/build"}
    for cell in CELLS:
        paths = [r.path for r in p.decision(f"{cell}collision").reasons]
        assert any(path[-1] == f"mesh:{SHARED}@assets" for path in paths)


def test_an_unrelated_document_schedules_no_mechanical_test(baseline):
    world, history = baseline
    world.docs = "sha256:docs-2"
    _, p = run(world, history)
    assert reran(p) == {"docs"} and p.to_run == {"docs": 1}


def test_a_runtime_upgrade_reruns_what_uses_that_runtime(baseline):
    world, history = baseline
    world.runtimes["mujoco"] = "3.4.0"
    _, p = run(world, history)
    assert reran(p) == {"cell_a/dynamics", "cell_b/dynamics"}
    [reason] = p.decision("cell_a/dynamics").reasons
    assert reason.path[-1] == "runtime:mujoco@content"
    assert (reason.before, reason.after) == ("3.3.0", "3.4.0")


def test_a_tolerance_change_reruns_the_pose_checks(baseline):
    world, history = baseline
    world.tolerance = 1e-4
    _, p = run(world, history)
    assert reran(p) == {f"{c}pose_{f}" for c in CELLS for f in ("tcp", "flange")}


def test_a_new_package_digest_always_gets_its_own_evidence(baseline):
    world, history = baseline
    world.meshes["arm_b/visual/link_1.stl"] = "d" * 64
    _, p = run(world, history)
    assert reran(p) == {"cell_b/build"}  # a visual mesh: no check of mechanics reads it


def test_restoring_the_inputs_reproduces_the_plan_without_overwriting_history(baseline):
    world, history = baseline
    original = world.text["cell_a/"]
    world.text["cell_a/"] = urdf(edited(joint_2=((0, 0, 0), (0, 0, 0), (0, -1, 0))))
    history, changed = run(world, history)
    assert "cell_a/pose_tcp" in reran(changed)
    newer = len(history.records)
    world.text["cell_a/"] = original
    restored = plan(world.graph(), world.jobs(), history)
    assert restored.counts["reuse"] == 11
    assert len(history.records) == newer  # planning writes nothing
    again = plan(world.graph(), world.jobs(), history)
    assert again.digest == restored.digest


def test_the_plan_is_deterministic(baseline):
    world, history = baseline
    world.docs = "sha256:docs-3"
    one = plan(world.graph(), world.jobs(), history)
    two = plan(world.graph(), list(reversed(world.jobs())), history)
    assert one.model_dump_json() == two.model_dump_json()


# No false pass ------------------------------------------------------------------------------


def test_an_incomplete_graph_reruns_everything(baseline):
    world, history = baseline
    world.incomplete = True
    p = plan(world.graph(), world.jobs(), history)
    assert p.counts["reuse"] == 0
    assert all(any(r.code == "GRAPH_INCOMPLETE" for r in d.reasons) for d in p.decisions)


def test_a_dependency_that_is_not_in_the_graph_reruns_its_job(baseline):
    world, history = baseline
    job = Job(id="cell_a/pose_tcp", kind="runtime",
              reads=(Dependency(key="cell_a/frame:tcp", aspect="kinematics"),))
    p = plan(world.graph(), [job], history)
    assert p.action(job.id) != "reuse"
    assert p.missing and p.missing[0].code == "INVENTORY_DEPENDENCY_MISSING"


def test_an_unread_mesh_never_lets_a_result_be_reused(baseline):
    world, history = baseline
    world.meshes[SHARED] = None
    p = plan(world.graph(), world.jobs(), history)
    assert p.action("cell_a/collision") == "rerun"
    assert any(r.code == "IDENTITY_UNKNOWN" for r in p.decision("cell_a/collision").reasons)
    # And it stays so: a result recorded on unknown inputs is not reused either.
    history, _ = run(world, history)
    assert plan(world.graph(), world.jobs(), history).action("cell_a/collision") == "rerun"


def test_an_interrupted_job_is_not_reused():
    world = World()
    g, jobs = world.graph(), world.jobs()
    p = plan(g, jobs, History())
    d = p.decision("docs")
    history, _ = accept(History(), p, "docs", input_key=d.input_key, status="not_run",
                        finished=False)
    again = plan(g, jobs, history)
    assert again.action("docs") == "rerun"
    assert again.decision("docs").reasons[0].code == "RESULT_NOT_REUSABLE"


def test_a_stale_worker_response_is_kept_but_never_reused(baseline):
    world, history = baseline
    old_plan = plan(world.graph(), world.jobs(), history)
    world.docs = "sha256:docs-2"
    new_plan = plan(world.graph(), world.jobs(), history)
    old_key = old_plan.decision("docs").input_key
    history, problems = accept(history, new_plan, "docs", input_key=old_key, status="pass")
    assert [d.code for d in problems] == ["JOB_RESULT_STALE"]
    assert history.records[-1].finished is False
    assert plan(world.graph(), world.jobs(), history).action("docs") == "rerun"


def test_a_passing_report_is_never_transplanted_to_new_bytes(baseline):
    world, history = baseline
    g = world.graph()
    p = plan(g, world.jobs(), history)
    d = p.decision("cell_a/build")
    wrong = report("build", Subject(artifact=ArtifactIdentity(kind="file", digest="sha256:other",
                                                              files=1, bytes=1)),
                   producer("ros2_description", "jazzy", "rdsa/1"),
                   [Check(id="colcon_build", status="pass")], ["colcon_build"])
    history, problems = accept(history, p, "cell_a/build", input_key=d.input_key,
                               status="pass", artifact=world.artifact("cell_a/"), report=wrong)
    assert [x.code for x in problems] == ["REPORT_STALE_BYTES"]
    assert history.records[-1].finished is False


def test_a_reused_artifact_report_must_still_hold_for_the_bytes(baseline):
    world, history = baseline
    # A record whose report was tampered with after the fact is not reused.
    last = history.latest("cell_a/build")
    assert last and last.report
    forged = last.report.model_copy(update={"level": "runtime"})
    tampered = History(records=tuple(r.model_copy(update={"report": forged})
                                     if r.sequence == last.sequence else r
                                     for r in history.records))
    p = plan(world.graph(), world.jobs(), tampered)
    assert p.action("cell_a/build") == "rerun"
    assert p.decision("cell_a/build").reasons[0].code == "REPORT_TAMPERED"


def test_mesh_shared_by_two_models_with_different_content_is_unknown():
    a = read_urdf(urdf(), digests=digests(urdf()))
    b = read_urdf(urdf(), digests=digests(urdf(), {SHARED: "c" * 64}))
    g = graph(model_graph(a, "a/"), model_graph(b, "b/"))
    node = next(n for n in g.nodes if n.key == f"mesh:{SHARED}")
    assert node.identities["assets"] is None
    assert [d.code for d in g.gaps] == ["INVENTORY_CONFLICT"]


def test_avoided_jobs_are_counted_against_a_full_recompute(baseline):
    world, history = baseline
    world.text["cell_b/"] = cell_b_text().replace('upper="0.04"', 'upper="0.05"', 1)
    _, p = run(world, history)
    # A finger limit is read by no job here but the package build.
    assert reran(p) == {"cell_b/build"} and p.avoided == 10
    assert math.isclose(p.avoided / len(p.decisions), 10 / 11)


# In a project's evidence folder (#294) ------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    from rdsa.project.store import ProjectStore
    from rdsa.workspace import Workspace

    for folder in ("input", "output"):
        (tmp_path / folder).mkdir()
    found = ProjectStore(Workspace(tmp_path / "input", tmp_path / "output"))
    found.create("cell", "cell")
    return found


def run_in(world: World, store, project: str = "cell"):
    """run(), with the history read from and written to the project's evidence folder."""
    history, found = load_history(store, project)
    assert found == []
    g, jobs = world.graph(), {j.id: j for j in world.jobs()}
    p = plan(g, jobs.values(), history)
    for d in p.decisions:
        if d.action == "reuse":
            continue
        made, problems = record(store, project, p, d.job, input_key=d.input_key, status="pass",
                                value=world.value(d.job), inputs=inputs_of(g, jobs[d.job]),
                                **delivered(world, jobs[d.job]))
        assert problems == [] and made.finished
    return p


def test_a_reopened_project_reuses_its_evidence(store):
    world = World()
    assert run_in(world, store).counts["run"] == 11
    history, _ = load_history(store, "cell")
    assert [r.sequence for r in history.records] == list(range(1, 12))
    assert run_in(world, store).counts == {"reuse": 11, "rerun": 0, "run": 0}
    world.docs = "sha256:docs-2"
    assert reran(run_in(world, store)) == {"docs"}
    records, _ = store.evidence("cell")
    assert len(records) == 12 and {r["kind"] for r in records} == {"rdsa.rerun-record"}


def test_two_workers_finishing_at_once_get_their_own_sequences(store):
    world = World()
    p = plan(world.graph(), world.jobs(), History())
    d = p.decision("docs")
    first, _ = record(store, "cell", p, "docs", input_key=d.input_key, status="pass")
    second, _ = record(store, "cell", p, "docs", input_key=d.input_key, status="fail")
    assert (first.sequence, second.sequence) == (1, 2)
    history, _ = load_history(store, "cell")
    assert history.latest("docs").status == "fail"


def test_other_evidence_and_damaged_records_are_never_reused(store):
    world = World()
    p = plan(world.graph(), world.jobs(), History())
    d = p.decision("docs")
    store.append_evidence("cell", {"job": "fk_check", "status": "pass"})  # another kind
    store.append_evidence("cell", {"kind": "rdsa.rerun-record", "version": "1.0", "job": "docs"})
    store.append_evidence("cell", {"kind": "rdsa.rerun-record", "version": "2.0"})
    history, found = load_history(store, "cell")
    assert history.records == ()
    assert [f.code for f in found] == ["RERUN_RECORD_UNREADABLE"] * 2
    assert [f.entity for f in found] == ["evidence/00000002.json", "evidence/00000003.json"]
    made, problems = record(store, "cell", p, "docs", input_key=d.input_key, status="pass")
    assert made.sequence == 4 and [f.code for f in problems] == ["RERUN_RECORD_UNREADABLE"] * 2
    assert plan(world.graph(), world.jobs(), load_history(store, "cell")[0]).action("docs") \
        == "reuse"


def test_a_stale_worker_in_a_project_is_kept_but_never_reused(store):
    world = World()
    old = plan(world.graph(), world.jobs(), History())
    world.docs = "sha256:docs-2"
    new = plan(world.graph(), world.jobs(), History())
    made, problems = record(store, "cell", new, "docs",
                            input_key=old.decision("docs").input_key, status="pass")
    assert [f.code for f in problems] == ["JOB_RESULT_STALE"] and made.finished is False
    history, _ = load_history(store, "cell")
    assert history.records[0].finished is False
    assert plan(world.graph(), world.jobs(), history).action("docs") == "rerun"


@pytest.mark.parametrize("name", ["dependency-graph", "rerun-plan"])
def test_the_schema_files_are_current(name):
    import json
    import os
    from pathlib import Path

    from rdsa.changes.plan import Plan

    model = {"dependency-graph": Graph, "rerun-plan": Plan}[name]
    path = Path(__file__).resolve().parents[2] / "schemas" / f"{name}-1.schema.json"
    text = json.dumps(model.model_json_schema(by_alias=True), indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text
