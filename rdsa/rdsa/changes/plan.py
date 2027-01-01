"""Which evidence is stale, and which checks to run again, from what each one depends on (#314).

A ``Graph`` holds nodes with stable keys and content identities, one per aspect: a joint has a
``kinematics`` identity (type, origin, axis, coupling, ends) and a ``limits`` one; a link has
``dynamics``, ``collision`` and ``visual``; a mesh its ``assets`` (the sha256 of its bytes); an
option, runtime, tolerance, scenario, file or delivered artifact its ``content``. Edges say which
aspect of a node needs which aspect of another: a link's place needs its parent joint, which
needs its own parent link, down to the root. A link's dynamics, collision and visual aspects are
its own (inertia and shapes in its frame); a job that needs them in the world, such as a
collision or a gravity check, also reads the links' kinematics. ``model_graph`` builds the
nodes and edges of a ResolvedModel; several models can share one graph, and a mesh is one node
however many links use it.

A ``Job`` is a check or a computation, with the aspects of the nodes it reads. Its input key is
the digest of the identities of everything it reaches. ``plan(graph, jobs, history)`` reuses an
earlier result only when the job's input key is the same and the result finished; it gives the
dependency path of every reason to run again. Unknown coverage never saves a job: a dependency
that is not in the graph, an identity that is not known, or a graph marked incomplete reruns it.

``History`` is append-only. ``accept`` adds a worker's result only when it answers this plan with
the input key the plan gave it; a result for older inputs is kept as history but can never be
reused for newer ones. A check that claims something about delivered bytes (``artifact``) is
reused only if its VerificationReport still applies to the artifact's current digest.

In a project (#294) the history lives in the project's append-only ``evidence/`` folder:
``record`` checks a result as ``accept`` does and appends it there, the store giving it its
sequence, and ``load_history`` reads it back, so that a reopened project reuses what still holds.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field, ValidationError

from rdsa.contracts.diagnostics import CheckStatus, Contract, Diagnostic
from rdsa.contracts.evidence import VerificationReport, digest_of
from rdsa.contracts.model import ResolvedModel

if TYPE_CHECKING:
    from rdsa.project.store import ProjectStore

GRAPH_SCHEMA = "rdsa.dependency-graph"
PLAN_SCHEMA = "rdsa.rerun-plan"
RECORD_KIND = "rdsa.rerun-record"  # the kind of a Record in a project's evidence folder
VERSION = "1.0"

Action = Literal["reuse", "rerun", "run"]
# What a job costs to run, for the plan's estimate. static: reads files. build: colcon or a
# package build. runtime: a simulator or ROS on a CPU. gpu: Isaac Sim and the like.
JobKind = Literal["computation", "static", "build", "runtime", "gpu", "docs"]


class Node(Contract):
    key: str = Field(description="Stable, such as joint:palm_joint, mesh:<address>, "
                                 "runtime:mujoco; a prefix such as cell_a/ keeps models apart")
    kind: str
    identities: dict[str, str | None] = Field(
        description="Aspect to content digest; None: not known, which never counts as unchanged")


class Edge(Contract):
    consumer: str
    consumer_aspect: str
    dependency: str
    dependency_aspect: str


class Graph(Contract):
    schema_: Literal["rdsa.dependency-graph"] = Field(default="rdsa.dependency-graph",
                                                      alias="schema")
    version: str = VERSION
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...] = ()
    complete: bool = Field(default=True, description="False: something the graph should hold is "
                           "missing, so every job reruns")
    gaps: tuple[Diagnostic, ...] = ()

    def digest(self) -> str:
        return digest_of(self.model_dump(mode="json", by_alias=True))


class Dependency(Contract):
    key: str
    aspect: str


class Job(Contract):
    id: str
    kind: JobKind
    reads: tuple[Dependency, ...]
    artifact: str | None = Field(default=None, description="Node key of the delivered bytes it "
                                 "makes a claim about; its report must apply to them")


class Record(Contract):
    """One finished or interrupted run, as a worker reported it. Never changed afterwards."""

    sequence: int
    job: str
    plan: str = Field(description="Digest of the plan that dispatched it")
    input_key: str
    inputs: dict[str, str | None] = Field(description="key@aspect to identity, as planned")
    status: CheckStatus
    finished: bool
    artifact: str | None = Field(default=None, description="Digest of the bytes it is about")
    report: VerificationReport | None = None
    value: str | None = Field(default=None, description="Digest of what it computed, to compare "
                              "with a full recompute")


class History(Contract):
    records: tuple[Record, ...] = ()

    def latest(self, job: str, input_key: str | None = None) -> Record | None:
        found = [r for r in self.records if r.job == job and
                 (input_key is None or r.input_key == input_key)]
        return found[-1] if found else None


class Reason(Contract):
    code: str
    message: str
    path: tuple[str, ...] = Field(default=(), description="From the job down to what changed, "
                                  "as key@aspect")
    before: str | None = None
    after: str | None = None
    change: str | None = Field(default=None, description="The ModelDiff code that explains it")


class Decision(Contract):
    job: str
    kind: JobKind
    action: Action
    input_key: str
    reasons: tuple[Reason, ...] = ()
    reuse: int | None = Field(default=None, description="Sequence of the record reused")


class Plan(Contract):
    schema_: Literal["rdsa.rerun-plan"] = Field(default="rdsa.rerun-plan", alias="schema")
    version: str = VERSION
    graph: str = Field(description="Digest of the graph it was planned on")
    decisions: tuple[Decision, ...]
    counts: dict[str, int]
    to_run: dict[str, int] = Field(description="Jobs to run by kind")
    avoided: int = Field(description="Jobs whose earlier result is reused")
    missing: tuple[Diagnostic, ...] = ()
    digest: str

    def action(self, job: str) -> Action:
        return next(d.action for d in self.decisions if d.job == job)

    def decision(self, job: str) -> Decision:
        return next(d for d in self.decisions if d.job == job)


# A ResolvedModel as nodes ------------------------------------------------------------------


def _inertial(inertial: Any) -> Any:
    """An inertial as ResolvedModel 1.0 wrote it while nothing in it is unknown, so that a
    stored record keeps its key; a value that is not there changes the key (#471)."""
    data = inertial.model_dump(mode="json")
    for item in (data, data.get("override") or {}):
        if not item.get("unknown"):
            item.pop("unknown", None)
    return data


def _limits(joint: Any) -> Any:
    """A joint's limits, and its damping and friction where the source gives them: a joint
    without <dynamics> keeps the key of ResolvedModel 1.0 (#471)."""
    limit = joint.limit.model_dump(mode="json") if joint.limit else None
    if joint.dynamics is None:
        return limit
    return {"limit": limit, "dynamics": joint.dynamics.model_dump(mode="json")}


def model_graph(model: ResolvedModel, prefix: str = "") -> tuple[list[Node], list[Edge]]:
    """Nodes and edges of a model. Link, joint and frame keys start with prefix; meshes do not,
    so two models that use the same mesh address share its node."""
    nodes: list[Node] = []
    edges: list[Edge] = []

    def e(consumer: str, ca: str, dependency: str, da: str) -> None:
        edges.append(Edge(consumer=consumer, consumer_aspect=ca, dependency=dependency,
                          dependency_aspect=da))

    meshes: dict[str, str | None] = {}
    parent = {j.child: j for j in model.joints}
    for link in model.links:
        key = f"{prefix}link:{link.name}"
        ids: dict[str, str | None] = {
            "dynamics": digest_of(_inertial(link.inertial))
            if link.inertial else digest_of(None),
            # A link's own place is its parent joint's; the link adds nothing of its own.
            "kinematics": digest_of(link.name)}
        for role in ("collision", "visual"):
            shapes = [g for g in link.geometry if g.role == role]
            ids[role] = digest_of([g.model_dump(mode="json", exclude={"asset_sha256"})
                                   for g in shapes])
            for g in shapes:
                if g.shape == "mesh" and g.uri:
                    meshes[g.uri] = g.asset_sha256 if g.uri not in meshes or meshes[g.uri] \
                        == g.asset_sha256 else None
                    e(key, role, f"mesh:{g.uri}", "assets")
        if link.name in parent:
            e(key, "kinematics", f"{prefix}joint:{parent[link.name].name}", "kinematics")
        if link.instance:
            e(key, "dynamics", f"{prefix}component:{link.instance}", "provenance")
        nodes.append(Node(key=key, kind="link", identities=ids))
    for joint in model.joints:
        key = f"{prefix}joint:{joint.name}"
        nodes.append(Node(key=key, kind="joint", identities={
            "kinematics": digest_of(joint.model_dump(
                mode="json", include={"type", "parent", "child", "origin", "axis", "mimic"})),
            "limits": digest_of(_limits(joint))}))
        e(key, "kinematics", f"{prefix}link:{joint.parent}", "kinematics")
        e(key, "limits", key, "kinematics")
        if joint.mimic:
            e(key, "kinematics", f"{prefix}joint:{joint.mimic.joint}", "kinematics")
    for frame in model.frames:
        key = f"{prefix}frame:{frame.name}"
        nodes.append(Node(key=key, kind="frame",
                          identities={"kinematics": digest_of(frame.link)}))
        e(key, "kinematics", f"{prefix}link:{frame.link}", "kinematics")
    for record in model.instances:
        nodes.append(Node(key=f"{prefix}component:{record.id}", kind="component",
                          identities={"provenance": digest_of(record.model_dump(mode="json"))}))
    for uri, sha in sorted(meshes.items()):
        nodes.append(Node(key=f"mesh:{uri}", kind="mesh", identities={"assets": sha}))
    return nodes, edges


def graph(*parts: tuple[Iterable[Node], Iterable[Edge]], nodes: Iterable[Node] = (),
          complete: bool = True, gaps: Iterable[Diagnostic] = ()) -> Graph:
    """One graph of several models' parts and other nodes. A key given twice must agree."""
    found: dict[str, Node] = {}
    edges: set[tuple[str, str, str, str]] = set()
    conflicts = list(gaps)
    for part_nodes, part_edges in [*parts, (nodes, ())]:
        for node in part_nodes:
            old = found.get(node.key)
            if old is not None and old != node:
                merged = {a: (old.identities.get(a) if old.identities.get(a) ==
                              node.identities.get(a) else None)
                          for a in old.identities.keys() | node.identities.keys()}
                node = node.model_copy(update={"identities": merged})
                conflicts.append(Diagnostic(
                    code="INVENTORY_CONFLICT", entity=node.key, severity="warning",
                    message=f"{node.key} is given twice with different content: it is unknown"))
            found[node.key] = node
        edges |= {(x.consumer, x.consumer_aspect, x.dependency, x.dependency_aspect)
                  for x in part_edges}
    return Graph(nodes=tuple(sorted(found.values(), key=lambda n: n.key)),
                 edges=tuple(Edge(consumer=a, consumer_aspect=b, dependency=c,
                                  dependency_aspect=d) for a, b, c, d in sorted(edges)),
                 complete=complete, gaps=tuple(conflicts))


def frame_reads(model: ResolvedModel, frame: str, prefix: str = "") -> tuple[Dependency, ...]:
    """What the pose of a named frame or link reads."""
    key = f"{prefix}frame:{frame}" if model.frame(frame) else f"{prefix}link:{frame}"
    return (Dependency(key=key, aspect="kinematics"),)


def all_links(model: ResolvedModel, aspects: Iterable[str], prefix: str = ""
              ) -> tuple[Dependency, ...]:
    return tuple(Dependency(key=f"{prefix}link:{link.name}", aspect=a)
                 for link in model.links for a in aspects)


# Planning ----------------------------------------------------------------------------------


def _closure(g: Graph, start: Iterable[Dependency]) -> tuple[dict[str, tuple[str, ...]],
                                                             list[str]]:
    """Every key@aspect reachable, with the path to it, and what is not in the graph."""
    nodes = {n.key: n for n in g.nodes}
    below: dict[str, list[str]] = {}
    for x in g.edges:
        below.setdefault(f"{x.consumer}@{x.consumer_aspect}", []).append(
            f"{x.dependency}@{x.dependency_aspect}")
    paths: dict[str, tuple[str, ...]] = {}
    missing: list[str] = []
    todo: list[tuple[str, tuple[str, ...]]] = [(f"{d.key}@{d.aspect}", ()) for d in start]
    while todo:
        item, path = todo.pop(0)
        if item in paths:
            continue
        paths[item] = (*path, item)
        key, _, aspect = item.rpartition("@")
        if key not in nodes or aspect not in nodes[key].identities:
            missing.append(item)
        for nxt in sorted(below.get(item, [])):
            todo.append((nxt, paths[item]))
    return paths, missing


def _identity(g: Graph, item: str) -> str | None:
    key, _, aspect = item.rpartition("@")
    node = next((n for n in g.nodes if n.key == key), None)
    return node.identities.get(aspect) if node else None


def _explain(item: str, diffs: Mapping[str, object]) -> str | None:
    """The code of the first ModelDiff change about this node, if a diff of its model is given."""
    key, _, aspect = item.rpartition("@")
    prefix, _, rest = key.rpartition("/")
    prefix = prefix + "/" if prefix else ""
    diff = diffs.get(prefix)
    kind, _, name = rest.partition(":")
    if diff is None:
        return None
    for c in getattr(diff, "changes", ()):
        if c.entity == name and c.kind in (kind, "inertial" if kind == "link" else kind,
                                           "geometry" if kind == "link" else kind) and \
                (aspect in c.affects or kind == "frame"):
            return c.code
    return None


def plan(g: Graph, jobs: Iterable[Job], history: History | None = None, *,
         diffs: Mapping[str, object] | None = None) -> Plan:
    """What to reuse and what to run, as a dry run: nothing is run or written. diffs maps a key
    prefix ("" for unprefixed keys) to the ModelDiff of that model, to name each change."""
    history = history or History()
    diffs = diffs or {}
    decisions = []
    missing_all: list[Diagnostic] = list(g.gaps)
    for job in sorted(jobs, key=lambda j: j.id):
        paths, missing = _closure(g, job.reads + ((Dependency(key=job.artifact,
                                                              aspect="content"),)
                                                  if job.artifact else ()))
        inputs = {item: _identity(g, item) for item in sorted(paths)}
        key = digest_of({"job": job.model_dump(mode="json"), "inputs": inputs})
        reasons: list[Reason] = []
        if not g.complete:
            reasons.append(Reason(code="GRAPH_INCOMPLETE", message="the dependency graph is "
                                  "marked incomplete, so nothing can be reused"))
        for item in missing:
            reasons.append(Reason(code="DEPENDENCY_UNKNOWN", path=paths[item],
                                  message=f"{item} is not in the graph"))
            missing_all.append(Diagnostic(code="INVENTORY_DEPENDENCY_MISSING", entity=item,
                                          path=f"jobs.{job.id}",
                                          message=f"job {job.id} reads {item}, which the graph "
                                                  "does not have",
                                          next_action="Add the node, or the job always reruns."))
        for item, value in inputs.items():
            if value is None and item not in missing:
                reasons.append(Reason(code="IDENTITY_UNKNOWN", path=paths[item],
                                      message=f"the content of {item} is not known"))
        same = history.latest(job.id, key)
        reuse = None
        if not reasons and same is not None:
            problem = _reusable(same, g, job)
            if problem is None:
                reuse = same
            else:
                reasons.append(problem)
        if reuse is not None:
            decisions.append(Decision(job=job.id, kind=job.kind, action="reuse", input_key=key,
                                      reuse=reuse.sequence))
            continue
        last = history.latest(job.id)
        if last is None:
            decisions.append(Decision(job=job.id, kind=job.kind, action="run", input_key=key,
                                      reasons=tuple(reasons) or (Reason(
                                          code="NEVER_RUN", message="no earlier result"),)))
            continue
        if last.input_key != key:
            for item in sorted(inputs.keys() | last.inputs.keys()):
                was, now = last.inputs.get(item), inputs.get(item)
                if was != now and now is not None and item not in missing:
                    reasons.append(Reason(
                        code="INPUT_CHANGED" if item in last.inputs else "INPUT_ADDED",
                        path=paths.get(item, (item,)), before=was, after=now,
                        message=f"{item} changed since result {last.sequence}",
                        change=_explain(item, diffs)))
                elif item not in inputs:
                    reasons.append(Reason(code="INPUT_REMOVED", path=(item,), before=was,
                                          message=f"{item} is no longer read"))
            if not reasons:
                reasons.append(Reason(code="JOB_CHANGED", message="the job's own definition "
                                      "changed"))
        elif not reasons:
            reasons.append(Reason(code="RESULT_NOT_REUSABLE", message="the earlier result did "
                                  "not finish"))
        decisions.append(Decision(job=job.id, kind=job.kind, action="rerun", input_key=key,
                                  reasons=tuple(reasons)))
    counts = {a: sum(d.action == a for d in decisions) for a in ("reuse", "rerun", "run")}
    to_run: dict[str, int] = {}
    for d in decisions:
        if d.action != "reuse":
            to_run[d.kind] = to_run.get(d.kind, 0) + 1
    body = {"graph": g.digest(), "decisions": tuple(decisions), "counts": counts,
            "to_run": dict(sorted(to_run.items())), "avoided": counts["reuse"],
            "missing": tuple(missing_all)}
    draft = Plan(digest="", **body)  # type: ignore[arg-type]
    return draft.model_copy(update={"digest": digest_of(
        draft.model_dump(mode="json", by_alias=True, exclude={"digest"}))})


def _reusable(record: Record, g: Graph, job: Job) -> Reason | None:
    if not record.finished or record.status in ("not_run", "unknown"):
        return Reason(code="RESULT_NOT_REUSABLE", message=f"result {record.sequence} is "
                      f"{record.status}{'' if record.finished else ', interrupted'}")
    if job.artifact is not None:
        current = _identity(g, f"{job.artifact}@content")
        report = record.report
        if report is None or current is None or record.artifact != current or \
                report.subject.artifact.digest != current:
            return Reason(code="REPORT_STALE_BYTES", path=(f"{job.artifact}@content",),
                          before=record.artifact, after=current,
                          message="the earlier report is not about the artifact's current bytes")
        from rdsa.contracts.evidence import ArtifactIdentity, applies_to

        found = applies_to(report, ArtifactIdentity(kind=report.subject.artifact.kind,
                                                    digest=current,
                                                    files=report.subject.artifact.files,
                                                    bytes=report.subject.artifact.bytes),
                           report.producer, report.runtimes)
        if found:
            return Reason(code=found[0].code, message=found[0].message)
    return None


def accept(history: History, current: Plan, job: str, *, input_key: str, status: CheckStatus,
           finished: bool = True, artifact: str | None = None,
           report: VerificationReport | None = None, value: str | None = None,
           inputs: Mapping[str, str | None] | None = None) -> tuple[History, list[Diagnostic]]:
    """History with a worker's result appended. A result is always kept, but marked unfinished
    (so never reused) if it does not answer this plan's job with the input key the plan gave, or
    if its report is about other bytes than it says."""
    problems = []
    planned = next((d for d in current.decisions if d.job == job), None)
    if planned is None or planned.input_key != input_key:
        problems.append(Diagnostic(
            code="JOB_RESULT_STALE", entity=job, expected=planned.input_key if planned else None,
            observed=input_key, message=f"the result for {job} answers other inputs than this "
            "plan's: it is kept as history and never reused for these",
            next_action="Run the job again from this plan."))
    if report is not None and artifact is not None and report.subject.artifact.digest != artifact:
        problems.append(Diagnostic(code="REPORT_STALE_BYTES", entity=job, expected=artifact,
                                   observed=report.subject.artifact.digest,
                                   message="the report is about other bytes than the result"))
    previous = next((r for r in reversed(history.records) if r.input_key == input_key), None)
    record = Record(sequence=len(history.records) + 1, job=job, plan=current.digest,
                    input_key=input_key, inputs=dict(inputs or (previous.inputs if previous
                                                                else {})),
                    status=status, finished=finished and not problems, artifact=artifact,
                    report=report, value=value)
    return History(records=(*history.records, record)), problems


def inputs_of(g: Graph, job: Job) -> dict[str, str | None]:
    """The key@aspect identities a job reads, as plan saw them: what a worker records."""
    paths, _ = _closure(g, job.reads + ((Dependency(key=job.artifact, aspect="content"),)
                                        if job.artifact else ()))
    return {item: _identity(g, item) for item in sorted(paths)}


# In a project's evidence folder (#294) ----------------------------------------------------------


def load_history(store: ProjectStore, project: str) -> tuple[History, list[Diagnostic]]:
    """The rerun records of a project's evidence folder, by the sequence the store gave them.
    Evidence of other kinds is left alone; a record that does not read is a warning, never
    reused."""
    data, found = store.evidence(project)
    records: list[Record] = []
    for item in data:
        if item.get("kind") != RECORD_KIND:
            continue
        body = {k: v for k, v in item.items() if k not in ("kind", "version")}
        try:
            if str(item.get("version", "")).split(".")[0] != VERSION.split(".")[0]:
                raise ValueError(f"version {item.get('version')}")
            records.append(Record.model_validate(body))
        except (ValidationError, ValueError) as exc:
            found.append(Diagnostic(
                code="RERUN_RECORD_UNREADABLE", category="artifact", severity="warning",
                entity=f"evidence/{int(item.get('sequence', 0)):08d}.json",
                message=f"a rerun record cannot be read ({type(exc).__name__}); its job runs "
                        "again", next_action="Leave it: the folder is append-only."))
    return History(records=tuple(records)), found


def record(store: ProjectStore, project: str, current: Plan, job: str, *, input_key: str,
           status: CheckStatus, **result: Any) -> tuple[Record, list[Diagnostic]]:
    """A worker's result, checked as ``accept`` checks it and appended to the project's evidence.
    The store gives it its sequence, so two workers finishing at once never share one."""
    history, found = load_history(store, project)
    updated, problems = accept(history, current, job, input_key=input_key, status=status,
                               **result)
    made = updated.records[-1]
    body = {"kind": RECORD_KIND, "version": VERSION,
            **made.model_dump(mode="json", by_alias=True, exclude={"sequence"})}
    sequence = store.append_evidence(project, body)
    return made.model_copy(update={"sequence": sequence}), [*found, *problems]
