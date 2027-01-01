"""Resolving an assembly, exporting it and verifying what was exported (#243, #245), for every
interface (#467). Their home before was rdsa.mcp.tools, which still names them."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from rdsa.cancel import stop_requested
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.evidence import VerificationReport
from rdsa.operations import Envelope, Needs, register, short
from rdsa.operations import Operation as Tool
from rdsa.operations.session import HANDLE_TTL_S, Context, with_payload
from rdsa.service.artifacts import ArtifactOut, ExportInput, VerifyInput
from rdsa.service.resolved import ResolveInput, Summary
from rdsa.service.resolved import summary as summarize

log = logging.getLogger("rdsa.mcp")


# resolve_assembly (#243) -----------------------------------------------------------------------



def resolve_assembly(context: Context, args: ResolveInput) -> Envelope:
    from rdsa.contracts.diagnostics import Check

    spec = with_payload(args)
    if isinstance(spec, Needs):
        return Envelope[Summary](status="needs_input", summary=short(spec.question), needs=spec)
    service = context.service_for(spec)
    resolution = service.resolution(spec)
    blocking = resolution.task.blocking
    incomplete = [] if blocking else _incomplete(resolution)
    handle = None
    if not blocking and not incomplete:
        handle = context.handles.issue("model", resolution, session=context.session,
                                       workspace=context.workspace)
    extra = [Check(id="model_complete", status="fail", diagnostics=tuple(incomplete))] \
        if incomplete else []
    result = summarize(resolution, handle, HANDLE_TTL_S if handle else None, extra)
    names = ", ".join(f"{p.part or p.instance}" for p in result.parts)
    if blocking:
        first = blocking[0]
        return Envelope[Summary](
            status="blocked", summary=short(f"{first.code}: {first.message}. The candidate "
                                            "is shown; no handle was made."),
            diagnostics=list(blocking), result=result)
    if incomplete:
        return Envelope[Summary](
            status="error", summary=short(f"{names} resolved, but {len(incomplete)} mesh files "
                                          "cannot be read; no handle was made"),
            diagnostics=incomplete, result=result)
    tcp = next((f for f in result.frames if f.name.endswith(".tcp")), None)
    where = f"; TCP at {', '.join(f'{v:.4f}' for v in tcp.xyz_m)} m" if tcp else ""
    return Envelope[Summary](
        status="ok", summary=short(f"{names}: revision {result.model_revision}{where}; "
                                   f"handle {handle}"), result=result)


def _incomplete(resolution: Any) -> list[Diagnostic]:
    from rdsa.service.resolved import unreadable_meshes

    return unreadable_meshes(resolution.model)


register(Tool(
    name="resolve_assembly", title="Resolve an assembly",
    description="Resolve an AssemblySpec into one model: parts in order, transforms, named "
    "frames (mount, flange, TCP) in world, payload and mounting checks, and unknowns. A model "
    "that resolves completely gets a handle for export_model; a blocked task is shown but gets "
    "no handle. Give a load the user named as payload_kg with payload_meaning, or leave the "
    "meaning unspecified to get the question to ask.",
    input=ResolveInput, output=Summary, run=resolve_assembly, slow=True))


# export_model and verify_artifact (#245) -------------------------------------------------------

def export_model(context: Context, args: ExportInput) -> Envelope:
    from rdsa.service.artifacts import answer, check_revision, export, request_key

    workspace = context.folders()
    resolution = context.resolution(args.model)
    check_revision(resolution, args.expected_revision)  # before any reuse (#447)
    name_hint = args.output_name
    service = context.service_for(resolution.spec)
    if name_hint is None:
        revision = resolution.model.identity.model_revision or "unpinned"
        name_hint = f"{resolution.model.name}-{args.target}-{revision[:8]}"
    key = request_key(resolution, args, name_hint, service.targets)
    earlier = context.exported.get(key)
    if earlier is not None:  # the same request again: the same artifact, if it is unchanged
        reused = _reuse(context, earlier, resolution)
        if reused is not None:
            return reused
    import os

    adopted = args.adopt and os.path.lexists(workspace.output_root / name_hint)
    artifact, output, preflight = export(service, workspace, resolution,
                                         args.model_copy(update={"output_name": name_hint}),
                                         stop_requested())
    artifact.output, artifact.preflight = output, preflight  # type: ignore[attr-defined]
    handle = context.handles.issue("artifact", artifact, session=context.session,
                                   workspace=context.workspace)
    context.exported[key] = handle
    result = answer(artifact, handle, output, preflight, resolution, adopted)
    return Envelope[ArtifactOut](status="ok", summary=short(
        (f"taken up {result.path}: its bytes are what this request writes" if adopted else
         f"wrote {result.path}: {result.files} files") +
        f", {result.digest[:19]}…; not verified yet"), result=result)


def _reuse(context: Context, earlier: str, resolution: Any) -> Envelope | None:
    """The answer of an earlier export of the same request, checked first (#468): its handle
    must still hold and its recorded inventory must still be the bytes on disk. An expired
    handle or a removed folder is no reuse: export again. Changed bytes are refused, since the
    path is taken by something that is no longer what was exported."""
    from rdsa.contracts.evidence import identify
    from rdsa.service.artifacts import answer

    try:
        held = context.handles.resolve(earlier, "artifact", session=context.session,
                                       workspace=context.workspace)
    except DiagnosticError:
        return None
    if held.path.is_symlink() or not held.path.exists():
        return None
    try:
        now = identify(held.path).digest
    except (OSError, ValueError):
        now = None
    if now != held.identity.digest:
        raise DiagnosticError([Diagnostic(
            code="ARTIFACT_CHANGED", entity=held.relative, expected=held.identity.digest,
            observed=now, message="the earlier export of this request was changed on disk "
            "since it was written; no earlier result applies to it",
            next_action="Give another output_name, or remove the changed folder and export "
                        "again.")])
    result = answer(held, earlier, held.output, held.preflight, resolution, True)
    return Envelope[ArtifactOut](status="ok", summary=short(
        f"already written: {result.path} ({result.digest[:19]}…)"), result=result)


def verify_artifact(context: Context, args: VerifyInput) -> Envelope:
    from rdsa.service.artifacts import NETWORK_LEVELS, verify

    # The operator's permissions, not the model's (#319, #322); the same check as a recipe's
    # dry run (#458).
    offline = context.privacy.authorize_verification(args.level, args.allow_network,
                                                     NETWORK_LEVELS) \
        and context.offline is not None
    artifact = artifact_of(context, args)
    if offline:  # every pin must be in the bundle first: there is no network fallback
        _offline_ready(context, artifact.path)
    found = verify(context.service(catalog=False).targets, artifact, args.level, args.allow_network,
                   stop_requested(), offline=offline)
    blocking = f"; {found.blocking.code}: {found.blocking.message}" if found.blocking else ""
    summary = f"{args.level}: {found.status} ({len(found.checks)} checks){blocking}"
    return Envelope[VerificationReport](
        status="ok", summary=short(summary), result=found,
        diagnostics=[found.blocking] if found.blocking and found.status == "fail" else [])


def _pins_of(path: Path) -> list[str]:
    """The dependencies.repos texts of an exported package, a folder or a ZIP."""
    import zipfile

    if path.is_file() and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            return [archive.read(n).decode("utf-8", "replace") for n in archive.namelist()
                    if n.endswith("/dependencies.repos") or n == "dependencies.repos"]
    return [p.read_text(encoding="utf-8") for p in sorted(path.rglob("dependencies.repos"))
            if not p.is_symlink()]


def _offline_ready(context: Context, path: Path) -> Any:
    from rdsa.offline import preflight

    found = preflight(context.offline, repos=_pins_of(path))  # type: ignore[arg-type]
    blocking = [i for i in found.missing if i.kind in ("manifest", "file", "source", "ros",
                                                        "tool", "permissions", "host")]
    if blocking:
        raise DiagnosticError([Diagnostic(
            code="OFFLINE_PREFLIGHT_FAILED", category="environment", entity=item.name,
            message=f"{item.kind} {item.name}: {item.reason}", expected=item.expected,
            observed=item.observed, next_action=item.supply) for item in blocking[:20]])
    return found


def artifact_of(context: Context, args: VerifyInput) -> Any:
    """The artifact a verification names: by its handle, or by path, expected_digest and
    target after a restart. Direct and queued verification share it (#448).

    With a handle, any of path, expected_digest, target and options that is given as well is
    an assertion about that artifact, and one that does not hold refuses the request before a
    verifier or job starts; omitted ones assert nothing. Without a handle all three of path,
    expected_digest and target are needed."""

    given = args.model_fields_set
    if args.artifact:
        artifact = context.handles.resolve(args.artifact, "artifact", session=context.session,
                                           workspace=context.workspace)
        conflicts = _handle_conflicts(context, args, given, artifact)
        if conflicts:
            raise DiagnosticError(conflicts)
        return artifact
    missing = [name for name in ("path", "expected_digest", "target")
               if not getattr(args, name)]
    if not missing:
        return _retained(context, args)
    if len(missing) == 3:
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_INVALID", path="artifact",
            message="give an artifact handle, or path, expected_digest and target",
            next_action="Use the handle export_model gave; after a restart, the path and digest "
                        "it reported.")])
    raise DiagnosticError([Diagnostic(
        code="ARGUMENT_INVALID", path=name,
        message=f"without an artifact handle, {name} is needed with "
                f"{' and '.join(n for n in ('path', 'expected_digest', 'target') if n != name)}",
        next_action="Give the path, digest and target export_model reported, or the artifact "
                    "handle instead.") for name in missing])


def _handle_conflicts(context: Context, args: VerifyInput, given: set[str],
                      artifact: Any) -> list[Diagnostic]:
    """Each assertion beside a handle that the handle's artifact does not meet."""
    found = []

    def conflict(field_name: str, expected: Any, observed: Any) -> None:
        found.append(Diagnostic(
            code="ARGUMENT_CONFLICT", path=field_name, expected=expected, observed=observed,
            message=f"{field_name} does not match the artifact of this handle",
            next_action=f"Give the handle alone, or the {field_name} export_model reported "
                        "for it."))

    if "path" in given and args.path is not None and args.path != artifact.relative:
        conflict("path", artifact.relative, args.path)
    if "expected_digest" in given and args.expected_digest is not None and \
            args.expected_digest != artifact.identity.digest:
        conflict("expected_digest", artifact.identity.digest, args.expected_digest)
    if "target" in given and args.target is not None and args.target != artifact.target:
        conflict("target", artifact.target, args.target)
    if "options" in given:
        held = artifact.options.model_dump(mode="json")
        try:
            asked = context.service(catalog=False).targets.options(artifact.target,
                                                                   args.options)
            asked_json = asked.model_dump(mode="json")
        except Exception:  # options the target refuses are not this artifact's either
            asked_json = args.options
        if asked_json != held:
            conflict("options", held, args.options)
    return found


def _retained(context: Context, args: VerifyInput) -> Any:
    """An artifact of an earlier session, named by its path and the digest it had."""
    from rdsa.contracts.evidence import identify, producer
    from rdsa.service.artifacts import Artifact
    from rdsa.workspace.roots import relative_parts

    workspace = context.folders()
    path = workspace.output_root.joinpath(*relative_parts(args.path or "", "artifact path"))
    if path.is_symlink() or not path.exists():
        raise DiagnosticError([Diagnostic(code="ARTIFACT_NOT_FOUND", entity=args.path,
                                          message="nothing is at this path in the output folder",
                                          next_action="Give the path export_model reported.")])
    registry = context.service(catalog=False).targets
    target = registry.get(args.target or "")
    options = registry.options(target.id, args.options)
    identity = identify(path)
    if identity.digest != args.expected_digest:
        raise DiagnosticError([Diagnostic(
            code="ARTIFACT_CHANGED", entity=args.path, expected=args.expected_digest,
            observed=identity.digest, message="these bytes are not the ones you named; no "
            "earlier result applies to them", next_action="Export again.")])
    made_by = producer(target.id, getattr(options, "ros_distro", None) or target.target_version,
                       target.version, options.model_dump(mode="json"))
    return Artifact(path=path, relative=args.path or "", target=target.id, options=options,
                    made_by=made_by, identity=identity, model_revision=None,
                    recipe_sha256=None, assets_sha256=None, request="retained")


register(Tool(
    name="export_model", title="Export a resolved model",
    description="WRITES a new folder under the output folder, never over anything: the model "
    "of a resolve_assembly handle as a target (ros2_description, urdf, urdf_bundle, xacro). "
    "Checks first that meshes, sources and xacro output are still those resolved "
    "(REVISION_CONFLICT, HANDLE_STALE otherwise) and that the target holds every feature. "
    "Returns an artifact handle, digest, inventory, assumptions, losses and what is unresolved. "
    "The same request again returns the same artifact; expected_revision is checked first "
    "every time.",
    input=ExportInput, output=ArtifactOut, run=export_model, read_only=False, slow=True))
register(Tool(
    name="verify_artifact", title="Verify an exported artifact",
    description="Runs one level of the target's checks on the artifact's bytes as they are now "
    "and returns a new VerificationReport bound to their digest. Writes only in a temporary "
    "folder. generated and static read files; build and runtime fetch the pinned sources and "
    "run colcon and the launch file: they need a server started with --allow-build, and "
    "either allow_network on a server started with --allow-network (NETWORK_DISABLED "
    "otherwise), or a server with --offline-bundle, whose preflight must pass first "
    "(OFFLINE_PREFLIGHT_FAILED, never a download). Name the artifact by its handle alone, or "
    "after a restart by path, expected_digest and target; anything given beside a handle must "
    "match it (ARGUMENT_CONFLICT). A missing runtime gives not_run, changed bytes "
    "ARTIFACT_CHANGED.",
    input=VerifyInput, output=VerificationReport, run=verify_artifact, read_only=False,
    slow=True))
