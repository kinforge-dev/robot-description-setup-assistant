"""MCP tool for joint-axis and mounting suggestions (#309): see rdsa.geometry.axes.

suggest_joint_axes reads mesh files (one per rigid body, with its unit) or one STEP or IGES file,
and returns the candidates with the ids of the features behind them, their errors and support,
and any abstention. With preview it also returns where a body would go at a test angle. It
reads only: nothing becomes a joint until the engineer confirms one in a draft (edit_draft).
"""
from __future__ import annotations

from typing import Any

from pydantic import Field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.operations import Envelope, Model, register, short
from rdsa.operations import Operation as Tool
from rdsa.operations.session import Context


class MeshBody(Model):
    body: str = Field(description="The rigid body (later link) this mesh is")
    path: str = Field(description="Input-relative mesh file, in the assembled pose")
    unit: str | None = Field(default=None, description="m, mm, cm or in; not for glTF or DAE "
                             "with a unit")


class PreviewInput(Model):
    candidate: str
    angle_rad: float = Field(ge=-6.3, le=6.3)
    sign: int = Field(default=1, description="1 or -1: which way positive turns")


class AxesInput(Model):
    meshes: list[MeshBody] = Field(default_factory=list, max_length=64)
    cad: str | None = Field(default=None, description="An input-relative STEP or IGES file "
                            "instead of meshes (needs the optional CAD reader)")
    angle_tolerance_rad: float | None = Field(default=None, gt=0, le=0.2)
    offset_tolerance_m: float | None = Field(default=None, gt=0, le=0.01)
    preview: PreviewInput | None = None


class AxesOut(Model):
    suggestions: dict[str, Any]
    preview_matrix: list[list[float]] | None = Field(
        default=None, description="Where the candidate's second body would go, 4x4, metres")


def suggest_joint_axes(context: Context, args: AxesInput) -> Envelope:
    from rdsa.geometry import axes
    from rdsa.geometry.decode import decode
    from rdsa.geometry.ingest import normalize

    work = context.folders(write=False)
    tolerances = axes.Tolerances(**{k: v for k, v in (
        ("angle_rad", args.angle_tolerance_rad), ("offset_m", args.offset_tolerance_m))
        if v is not None})
    if (args.cad is None) == (not args.meshes):
        raise DiagnosticError([Diagnostic(
            code="AXIS_INPUT_INVALID", category="input",
            message="give either meshes (one per body) or one cad file",
            next_action="Pass meshes=[{body, path, unit}] or cad=<file.step>.")])
    features: list[axes.Feature] = []
    if args.cad is not None:
        from rdsa.geometry import step

        reader = step.import_iges if args.cad.lower().endswith((".igs", ".iges")) else \
            step.import_step
        result, meshes = reader(work, args.cad)
        bodies, features = axes.from_import(result, meshes)
    else:
        bodies = []
        questions: list[Diagnostic] = []
        for item in args.meshes:
            resolved = work.relative(work.input_path(item.path))
            mesh = decode(work.input_path(item.path), resolved, work.limits,
                          root=work.input_root)
            _norm, asked, points = normalize(mesh, resolved, item.unit, "as_authored")
            questions += asked
            bodies.append(axes.Body(id=item.body, points=tuple(points),
                                    triangles=tuple(mesh.triangles)))
        if questions:
            raise DiagnosticError(questions)
    found = axes.suggest(bodies, features, tolerances)
    matrix = None
    if args.preview is not None:
        candidate = found.candidate(args.preview.candidate)
        if candidate is None:
            raise DiagnosticError([Diagnostic(
                code="AXIS_CANDIDATE_STALE", category="artifact", entity=args.preview.candidate,
                message="this candidate is not among the current suggestions",
                next_action="Use an id from this answer.")])
        matrix = [list(row) for row in axes.preview(candidate, args.preview.angle_rad,
                                                   args.preview.sign)]
    revolute = [c for c in found.candidates if c.kind == "revolute"]
    summary = (f"{len(revolute)} axis candidates, "
               f"{sum(c.kind == 'fixed' for c in found.candidates)} fixed, "
               f"{sum(c.kind == 'mount' for c in found.candidates)} mounting surfaces"
               + ("; no axis: " + found.abstentions[0].message if found.abstentions else ""))
    return Envelope[AxesOut](
        status="ok", summary=short(summary), diagnostics=list(found.abstentions),
        result=AxesOut(suggestions=found.model_dump(mode="json", by_alias=True),
                       preview_matrix=matrix))


register(Tool(
    name="suggest_joint_axes", title="Suggest joint axes and mounting surfaces",
    description="READS ONLY: fits planes and cylinders to each body's mesh (or reads a STEP or "
    "IGES file's analytic faces) and suggests revolute axes where cylinders of two bodies share "
    "an axis, fixed evidence where several axes lock two bodies (a bolt pattern), and mounting "
    "surfaces where faces meet. Each candidate has evidence ids, errors and support; a shared "
    "axis of three bodies needs a selection; without evidence it abstains and says what to do. "
    "Nothing becomes a joint: confirm one with edit_draft, giving type, parent, direction, zero "
    "pose and limits. preview returns where a body goes at a test angle.",
    input=AxesInput, output=AxesOut, run=suggest_joint_axes, slow=True))
