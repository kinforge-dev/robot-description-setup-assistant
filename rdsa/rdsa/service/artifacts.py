"""Exporting a resolved model and verifying what was written (#245), without any transport.

``export`` writes one artifact: it confirms that the model still is the one resolved (meshes,
source commits and xacro's output, read again past every cache), runs the target's preflight,
lets the exporter write into a staging folder, confirms the inputs again, and only then
publishes under a name that nothing has. A failure, a cancel or a change during staging leaves
no artifact and never touches an earlier one.

``verify`` runs one level of the target's verifier on the bytes that are there now: it reads
their digest before and after, refuses bytes that differ from the artifact's, and makes a new
VerificationReport for each attempt. A missing runtime makes checks not_run, never pass.
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from rdsa.contracts.diagnostics import Check, Diagnostic, DiagnosticError
from rdsa.contracts.evidence import (
    ArtifactIdentity,
    Producer,
    Subject,
    VerificationReport,
    digest_of,
    identify,
    producer,
    redact,
    report,
)

SHOWN_FILES = 200  # of an inventory in an answer; the rest is counted
MESSAGE = 1000  # characters of a diagnostic message in a report at most
NETWORK_LEVELS = ("build", "runtime")


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ExportInput(Out):
    model: str = Field(description="Handle from resolve_assembly")
    expected_revision: str | None = Field(
        default=None, description="The model_revision you reviewed; another one is refused")
    target: str = Field(description="Target id from get_capabilities, such as ros2_description")
    options: dict[str, Any] = Field(default_factory=dict, description=(
        "The target's options: their names are in get_capabilities, their schema in "
        "get_capabilities with detail true. Leave it empty for the defaults"))
    output_name: str | None = Field(
        default=None, description="Name under the output folder; it must not exist. Default: "
        "<model>-<target>-<revision>")
    strict: bool = Field(default=True, description="Refuse a feature the target cannot hold")
    allow_approximations: list[str] = Field(
        default_factory=list, description="Features the user agreed to approximate")
    adopt: bool = Field(default=False, description="When output_name is taken: if what is "
                        "there is exactly what this request writes, answer with it (reused "
                        "true), as after a run that stopped once it had published; other bytes "
                        "are ARTIFACT_CHANGED. Nothing is ever replaced")


class FileOut(Out):
    path: str
    size: int
    sha256: str


class LossOut(Out):
    kind: str
    feature: str
    count: int
    detail: str | None


class ArtifactOut(Out):
    artifact: str = Field(description="Handle for verify_artifact")
    path: str = Field(description="Relative to the output folder")
    entry: str | None
    target: str
    digest: str
    files: int
    bytes: int
    inventory: list[FileOut]
    model_revision: str | None
    reused: bool = Field(description="The same request had already written this artifact")
    producer: dict[str, Any] | None = Field(default=None, description="What made it: the "
                                            "target and its version, the exporter's version "
                                            "and the options (#474)")
    assumptions: list[str]
    losses: list[LossOut]
    unresolved: list[str] = Field(description="What this artifact does not show")
    omitted: int


class VerifyInput(Out):
    """Name the artifact by its handle, or after a restart by path, expected_digest and target.
    Beside a handle, each of those that is given must match the handle's artifact
    (ARGUMENT_CONFLICT otherwise); without one, all three are needed (#448)."""

    artifact: str | None = Field(default=None, description="Handle from export_model. Give it "
                                 "alone; any path, expected_digest, target or options beside it "
                                 "must match its artifact (ARGUMENT_CONFLICT otherwise)")
    path: str | None = Field(
        default=None, description="Instead of a handle, after a restart: the artifact's path "
        "under the output folder, with expected_digest and target (all three needed)")
    expected_digest: str | None = Field(default=None, description="With path: the digest "
                                        "export_model reported")
    target: str | None = Field(default=None, description="With path: the artifact's target")
    options: dict[str, Any] = Field(default_factory=dict, description="With path: the options "
                                    "it was exported with")
    level: str = Field(description="Such as generated, static, build or runtime; "
                       "get_capabilities lists each target's levels")
    allow_network: bool = Field(
        default=False, description="build and runtime fetch the pinned sources; the user must "
        "allow it")


@dataclass
class Artifact:
    """What an artifact handle stands for."""

    path: Path
    relative: str
    target: str
    options: Any
    made_by: Producer
    identity: ArtifactIdentity
    model_revision: str | None
    recipe_sha256: str | None
    assets_sha256: str | None
    request: str
    reports: list[VerificationReport] = field(default_factory=list)


def _error(code: str, message: str, **extra: Any) -> DiagnosticError:
    return DiagnosticError([Diagnostic(code=code, message=message, **extra)])


def request_key(resolution: Any, args: ExportInput, name: str, registry: Any = None) -> str:
    """What makes two export requests the same (#468): the resolved model's identity, the
    target with its version and its exporter, the options as the target normalizes them, the
    output name, strictness and the approved losses. Only this session's cache uses it."""
    target: Any = None
    options: Any = args.options
    if registry is not None:
        try:
            target = registry.get(args.target)
            options = registry.options(args.target, args.options).model_dump(mode="json")
        except DiagnosticError:  # export() refuses the request with the same reason
            target = None
    return digest_of({"model": resolution.model.identity.model_dump(mode="json"),
                      "target": args.target, "options": options, "name": name,
                      "exporter": getattr(target, "version", None),
                      "target_version": getattr(target, "target_version", None),
                      "strict": args.strict, "allow": sorted(args.allow_approximations)})


def check_revision(resolution: Any, expected: str | None) -> None:
    """REVISION_CONFLICT unless the model is the revision the caller reviewed (#447).

    The one precondition of every export, run before anything else looks at the request, so a
    request that was refused once is refused again after an earlier export of the same model.
    An omitted expected revision accepts the revision of the handle."""
    observed = resolution.model.identity.model_revision
    if expected is not None and expected != observed:
        raise _error("REVISION_CONFLICT", "the model is not the revision you reviewed",
                     path="expected_revision", expected=expected, observed=observed,
                     next_action="Review the model of this handle, or resolve again.")


def _changed(uri: str, digest: str, observed: str) -> Diagnostic:
    return Diagnostic(
        code="REVISION_CONFLICT", entity=uri, role="mesh", expected=digest, observed=observed,
        message=f"the staged copy of {uri} is not the mesh that was resolved",
        next_action="Resolve the assembly again; nothing was published.")


def staged_meshes(root: Path, snapshot: dict[str, Any],
                  staged: dict[str, str] | None = None) -> list[Diagnostic]:
    """A copied mesh whose bytes are not those that were resolved: a change during staging.

    staged maps a source address to the path of its copy under root, as the exporter wrote it
    (#453): each copy is compared with its own digest, and a declared copy that is not there is
    reported. Without it, a copy is found by its path: the one that ends in the package and the
    path in it, or, where a target drops the package, one that ends in the path in the package
    and whose bytes are those of none of the addresses that share that path."""
    from rdsa.contracts.evidence import sha256_file

    found: list[Diagnostic] = []
    hashes: dict[Path, str] = {}

    def digest_of_file(file: Path) -> str:
        if file not in hashes:
            hashes[file] = sha256_file(file)
        return hashes[file]

    if staged is not None:
        for uri, relative in sorted(staged.items()):
            digest = snapshot.get(uri)
            if not digest:
                continue
            file = root / relative
            if not file.is_file():
                found.append(Diagnostic(
                    code="EXPORT_INCOMPLETE", entity=uri, role="mesh", path=relative,
                    message=f"the copy of {uri} that the export declared is not there",
                    next_action="Export again; nothing was published."))
            elif digest_of_file(file) != digest:
                found.append(_changed(uri, digest, digest_of_file(file)))
        return found
    files = [f for f in root.rglob("*") if f.is_file()]  # once, not once per mesh
    posix = {f: "/" + f.relative_to(root).as_posix() for f in files}
    tails = {uri: uri.split("://", 1)[-1] for uri in snapshot}
    by_inner: dict[str, set[str]] = {}
    for uri, tail in tails.items():
        if snapshot[uri]:
            by_inner.setdefault(tail.split("/", 1)[-1], set()).add(snapshot[uri])
    for uri, digest in snapshot.items():
        if not digest:
            continue
        tail = tails[uri]
        exact = [f for f in files if posix[f].endswith("/" + tail)]
        if exact:
            found += [_changed(uri, digest, digest_of_file(f)) for f in exact
                      if digest_of_file(f) != digest]
            continue
        inner = tail.split("/", 1)[-1]
        allowed = by_inner.get(inner, set())
        found += [_changed(uri, digest, digest_of_file(f)) for f in files
                  if posix[f].endswith("/" + inner) and digest_of_file(f) not in allowed]
    return found


def output_problems(target: str, output: Any, folder: Path) -> list[Diagnostic]:
    """TARGET_OUTPUT_MALFORMED when an exporter did not answer with an ExportOutput whose
    files are inside its folder and there (#478): a target of an installed adapter is held to
    the same contract as a built-in one."""
    from rdsa.targets import ExportOutput

    def bad(message: str, **extra: Any) -> list[Diagnostic]:
        return [Diagnostic(code="TARGET_OUTPUT_MALFORMED", entity=target, category="internal",
                           message=message, next_action="Report this to the target's "
                           "author; nothing was published.", **extra)]

    if not isinstance(output, ExportOutput):
        return bad(f"the exporter answered {type(output).__name__}, not an ExportOutput")
    root = folder.resolve()
    for name in output.files:
        path = (folder / name)
        if Path(name).is_absolute() or ".." in Path(name).parts or \
                root not in (path.resolve(), *path.resolve().parents):
            return bad(f"the exporter listed {name}, which is not inside its folder",
                       observed=name)
        if not path.exists():
            return bad(f"the exporter listed {name} but did not write it", observed=name)
    if output.entry is not None and not (folder / output.entry).exists():
        return bad(f"the exporter's entry {output.entry} is not there", observed=output.entry)
    return []


def export(service: Any, workspace: Any, resolution: Any, args: ExportInput,
           stop: threading.Event | None = None) -> tuple[Artifact, Any, Any]:
    """Write one artifact. Returns it, the exporter's output and the preflight."""
    from rdsa.targets import ExportJob
    from rdsa.workspace.staging import adopt_directory, publish_directory

    registry = service.targets
    model = resolution.model
    revision = model.identity.model_revision
    check_revision(resolution, args.expected_revision)
    if resolution.task.blocking:  # a handle is only made without them; checked anyway
        raise DiagnosticError(resolution.task.blocking)
    target = registry.get(args.target)
    from .mixed import source_kind

    # What the target is written from, declared by the target (#470): the same check as
    # Registry.compatibility, which the recipe dry run and check_export use.
    refused = registry.source_check(target.id, source_kind(service, resolution.spec))
    if refused:
        raise DiagnosticError(list(refused))
    options = registry.options(args.target, args.options)
    if target.id in {a.id for a in getattr(registry, "adapters", ()) if a.state == "enabled"}:
        probe = target.probe()  # an adapter says what it needs to export here (#478)
        if not probe.available:
            raise DiagnosticError(list(probe.missing) or [Diagnostic(
                code="TARGET_RUNTIME_UNAVAILABLE", entity=target.id, category="environment",
                message=f"the exporter of {target.id} cannot run here",
                next_action="Install what the adapter needs, or choose another target.")])
    preflight = registry.preflight(model, args.target, strict=args.strict,
                                   allow=tuple(args.allow_approximations))
    if not preflight.ok:
        raise DiagnosticError(list(preflight.blocked))
    changed = service.confirm(resolution)
    if changed:
        raise DiagnosticError(changed)
    source = service.export_source(resolution)
    name = args.output_name or f"{model.name}-{args.target}-{(revision or 'unpinned')[:8]}"
    holder: dict[str, Any] = {}

    def build(folder: Path) -> None:
        folder.mkdir()
        if stop is not None and stop.is_set():
            raise _error("JOB_CANCELLED", "the export was cancelled before it wrote anything")
        holder["output"] = target.export(ExportJob(model=model, options=options,
                                                   destination=folder, source=source))
        malformed = output_problems(target.id, holder["output"], folder)
        if malformed:  # an exporter's answer is checked before anything is published (#478)
            raise DiagnosticError(malformed)
        if stop is not None and stop.is_set():
            raise _error("JOB_CANCELLED", "the export was cancelled; nothing was published")
        staged = getattr(holder["output"], "staged", None)
        during = [*service.confirm(resolution),
                  *staged_meshes(folder, model.snapshot, dict(staged) if staged else None)]
        if during:
            raise DiagnosticError(during)

    published = adopt_directory(workspace, name, build) if args.adopt else None
    published = published or publish_directory(workspace, name, build)
    output = holder["output"]
    made_by = producer(target.id, getattr(options, "ros_distro", None) or target.target_version,
                       target.version, options.model_dump(mode="json"))
    artifact = Artifact(
        path=published.path, relative=published.name, target=target.id, options=options,
        made_by=made_by, identity=identify(published.path), model_revision=revision,
        recipe_sha256=model.identity.recipe_sha256,
        assets_sha256=model.identity.assets_sha256,
        request=request_key(resolution, args, name, registry))
    if artifact.identity.digest != published.digest:
        raise _error("INTERNAL_DIGEST_MISMATCH", "the published inventory and its digest differ",
                     expected=published.digest, observed=artifact.identity.digest)
    return artifact, output, preflight


def answer(artifact: Artifact, handle: str, output: Any, preflight: Any, resolution: Any,
           reused: bool) -> ArtifactOut:
    from rdsa.contracts.evidence import inventory

    entries = inventory(artifact.path) if artifact.path.is_dir() else []
    unresolved = [f"{d.code}: {d.message}" for d in
                  (*resolution.model.unknowns, *resolution.model.unsupported)][:20]
    unresolved += [f"not checked: {item}" for item in resolution.task.payload.unchecked]
    unresolved.append("not verified yet: run verify_artifact at the level you need")
    return ArtifactOut(
        artifact=handle, path=artifact.relative, entry=getattr(output, "entry", None),
        target=artifact.target, digest=artifact.identity.digest,
        files=artifact.identity.files, bytes=artifact.identity.bytes,
        inventory=[FileOut(path=e.path, size=e.size, sha256=e.sha256)
                   for e in entries[:SHOWN_FILES]],
        model_revision=artifact.model_revision, reused=reused,
        producer=artifact.made_by.model_dump(mode="json") if artifact.made_by else None,
        assumptions=list(getattr(output, "assumptions", ())),
        losses=[LossOut(kind=loss.kind, feature=loss.feature, count=loss.count,
                        detail=loss.detail)
                for loss in (*preflight.losses, *getattr(output, "losses", ()))
                if loss.kind != "preserved"],
        unresolved=unresolved, omitted=max(0, len(entries) - SHOWN_FILES))


def _bounded(check: Check) -> Check:
    return check.model_copy(update={"diagnostics": tuple(
        d.model_copy(update={"message": redact(d.message)[:MESSAGE]})
        for d in check.diagnostics), "summary": redact(check.summary)[:MESSAGE]})


def verify(registry: Any, artifact: Artifact, level: str, allow_network: bool,
           stop: threading.Event | None = None,
           run: Callable[..., list[Check]] | None = None,
           offline: bool = False) -> VerificationReport:
    """One attempt at one level, on the bytes there are now."""
    target = registry.get(artifact.target)
    verifier = target.verifier
    if verifier is None:
        raise _error("VERIFIER_MISSING", f"{target.id} has no verifier",
                     entity=target.id, next_action="Check the files yourself, or export to a "
                     "target that has one.")
    if level not in verifier.levels:
        raise _error("ARGUMENT_INVALID", f"{target.id} has no level {level}", path="level",
                     observed=level, expected=list(verifier.levels))
    if level in NETWORK_LEVELS and not allow_network and not offline:
        raise _error("NETWORK_NOT_ALLOWED", f"the level {level} fetches the pinned sources "
                     "from the network", path="allow_network",
                     next_action="Ask the user, then call again with allow_network true; the "
                                 "level generated needs no network.")
    before = identify(artifact.path)
    subject = Subject(artifact=before, model_revision=artifact.model_revision,
                      recipe_sha256=artifact.recipe_sha256, assets_sha256=artifact.assets_sha256)
    if before.digest != artifact.identity.digest:
        raise _error("ARTIFACT_CHANGED", "the artifact's bytes are not those that were exported",
                     entity=artifact.relative, expected=artifact.identity.digest,
                     observed=before.digest, next_action="Export again; earlier reports do not "
                     "hold for these bytes.")
    probe = verifier.probe(level)
    runtimes = (*probe.runtimes, *verifier.runtime())
    from rdsa.cancel import run_with_stop

    work = run or verifier.verify
    try:
        checks = run_with_stop(stop or threading.Event(),
                               lambda: work(artifact.path, level, artifact.options))
    except DiagnosticError:
        raise
    except Exception as error:  # a verifier that breaks is a failed check, not a pass
        checks = [Check(id="verifier", status="fail", diagnostics=(Diagnostic(
            code="VERIFIER_FAILED", category="internal",
            message=f"{type(error).__name__}: {str(error)[:300]}",
            next_action="Report this; the artifact is not verified."),))]
    if stop is not None and stop.is_set():
        raise _error("JOB_CANCELLED", "the verification was cancelled; no report was made")
    after = identify(artifact.path)
    checks = [_bounded(c) for c in checks]
    if after.digest != before.digest:
        checks.append(Check(id="artifact_unchanged", status="fail", diagnostics=(Diagnostic(
            code="ARTIFACT_CHANGED", entity=artifact.relative, expected=before.digest,
            observed=after.digest, message="the artifact changed while it was verified"),)))
    required = (*verifier.levels[level], *(("artifact_unchanged",)
                                           if after.digest != before.digest else ()))
    found = report(level, subject, artifact.made_by, checks, required, runtimes)
    artifact.reports.append(found)
    return found
