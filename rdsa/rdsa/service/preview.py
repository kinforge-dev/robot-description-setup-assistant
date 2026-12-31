"""render_preview (#244): a picture of the exact model behind a resolve_assembly handle.

The answer always says which model it shows (revision and digests), at which joint vector,
from where, with which layers, and where the TCP and the other named frames are at that pose,
computed with the kinematics the export checks use. The PNG is extra: where it cannot be drawn
the answer says why in text and the model handle stays good. A picture is ``complete`` only if
every geometry of the chosen layers was drawn; otherwise it is ``partial`` and each missing
file is listed and drawn as a magenta box inside a magenta border.

Pictures are cached by everything that can change their pixels: session, workspace, model
revision and digests, render version, pose, camera, layers and size. A cached picture is only
ever served for the handle that made it, after the handle was checked again.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.spec import input_schema as spec_schema

MAX_SIDE = 1024
MAX_PNG_BYTES = 2_000_000  # a bigger picture is not sent; the answer says so
MAX_FRAMES = 50
CACHE = 32  # pictures kept per server
URI = "rdsa://preview/"
Layer = Literal["visual", "collision", "frames", "grid"]
View = Literal["iso", "front", "back", "left", "right", "top"]
DEFAULT_LAYERS: tuple[Layer, ...] = ("visual", "frames", "grid")


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class PreviewInput(Out):
    model: str | None = Field(default=None, description="A handle from resolve_assembly")
    spec: Annotated[dict[str, Any] | None, WithJsonSchema(
        {"anyOf": [spec_schema(), {"type": "null"}]})] = Field(
        default=None, description="Instead of model: an AssemblySpec 1.x to draw as it "
        "resolves now, also when it is blocked or incomplete; no handle is made")
    joints: dict[str, float] = Field(
        default_factory=dict, description="Joint positions by name; the others are neutral "
        "(0, or the middle of the limits where 0 is outside them). Mimic joints follow")
    angle_unit: Literal["rad", "deg"] = Field(default="rad",
                                              description="Of revolute values in joints")
    layers: list[Layer] = Field(default_factory=lambda: list(DEFAULT_LAYERS),
                                description="collision draws the collision geometry over the "
                                "visual in orange")
    tcp: str | None = Field(default=None, description="The named frame to report and draw as "
                            "the TCP, such as gripper.tcp; default the last *.tcp frame")
    view: View = "iso"
    azimuth_deg: float | None = Field(default=None, ge=-360, le=360,
                                      description="Overrides view: from +X towards +Y")
    elevation_deg: float | None = Field(default=None, ge=-90, le=90)
    target_m: tuple[float, float, float] | None = Field(
        default=None, description="Point looked at; default the middle of the model")
    distance_m: float | None = Field(default=None, gt=0, le=100,
                                     description="Default: the whole model fits")
    width: int = Field(default=640, ge=64, le=MAX_SIDE)
    height: int = Field(default=480, ge=64, le=MAX_SIDE)
    image: bool = Field(default=True, description="False: only the text and numbers")


class FramePose(Out):
    name: str
    link: str
    xyz_m: tuple[float, float, float]
    rpy_rad: tuple[float, float, float]
    quat_xyzw: tuple[float, float, float, float]


class MissingAsset(Out):
    link: str
    role: str
    uri: str | None
    reason: str


class ImageOut(Out):
    uri: str = Field(description="resources/read gives the PNG while the model handle is good")
    mime_type: Literal["image/png"] = "image/png"
    width: int
    height: int
    bytes: int
    sha256: str


class PreviewOut(Out):
    status: Literal["complete", "partial", "not_rendered"] = Field(
        description="complete: every geometry of the layers is drawn. partial: some is "
        "missing (see missing). not_rendered: only text; see the diagnostics")
    model_handle: str | None
    model_revision: str | None
    urdf_sha256: str
    assets_sha256: str | None
    workspace: str
    render_version: str
    image: ImageOut | None
    pose: dict[str, float] = Field(description="Every movable joint, rad or m, as drawn")
    neutral: list[str] = Field(description="Joints not given, at their neutral position")
    layers: list[str]
    camera: dict[str, Any] | None
    tcp: FramePose | None
    frames: list[FramePose]
    missing: list[MissingAsset]
    triangles: dict[str, int]
    cached: bool
    description: str = Field(description="A short text of what the picture shows")


@dataclass
class Held:
    """What a preview handle stands for."""

    out: PreviewOut
    png: bytes | None
    resolution: Any
    key: str


def _frame(name: str, link: str, pose: Any) -> FramePose:
    """A FramePose of an rdsa.export.kinematics.Pose."""
    from rdsa.preview import _quat_matrix

    from .resolved import rpy

    rotation = _quat_matrix(pose.quat)
    return FramePose(name=name, link=link, xyz_m=pose.xyz, quat_xyzw=pose.quat,
                     rpy_rad=rpy(tuple(v for row in rotation for v in row)))


def pose_of(model: Any, args: PreviewInput) -> tuple[dict[str, float], list[str]]:
    """The joint vector to draw: given values checked against the joints and their limits."""
    movable = {j.name: j for j in model.joints if j.type != "fixed"}
    problems = []
    values: dict[str, float] = {}
    for name, value in sorted(args.joints.items()):
        joint = movable.get(name)
        if joint is None:
            problems.append(Diagnostic(
                code="ARGUMENT_JOINT_UNKNOWN", path=f"joints.{name}", entity=name,
                message=f"{name} is not a movable joint of this model",
                expected=sorted(movable)[:40], next_action="Use a name from expected."))
            continue
        if joint.mimic is not None:
            problems.append(Diagnostic(
                code="ARGUMENT_JOINT_MIMIC", path=f"joints.{name}", entity=name,
                message=f"{name} follows {joint.mimic.joint}; give that joint instead",
                next_action=f"Set {joint.mimic.joint}."))
            continue
        if not math.isfinite(value):
            problems.append(Diagnostic(code="ARGUMENT_JOINT_VALUE", path=f"joints.{name}",
                                       message="not a finite number"))
            continue
        if args.angle_unit == "deg" and joint.type in ("revolute", "continuous"):
            value = math.radians(value)
        limit = joint.limit
        if joint.type != "continuous" and limit and limit.lower is not None and \
                limit.upper is not None and not limit.lower - 1e-9 <= value <= limit.upper + 1e-9:
            problems.append(Diagnostic(
                code="ARGUMENT_JOINT_OUT_OF_LIMITS", path=f"joints.{name}", entity=name,
                unit="m" if joint.type == "prismatic" else "rad", observed=value,
                expected=[limit.lower, limit.upper],
                message=f"{name} at {value:.6g} is outside its limits "
                        f"{limit.lower:.6g} to {limit.upper:.6g}",
                next_action="Give a value inside the limits."))
            continue
        values[name] = value
    if problems:
        raise DiagnosticError(problems)
    neutral = []
    for name, joint in movable.items():
        if name in values or joint.mimic is not None:
            continue
        limit = joint.limit
        value = 0.0
        if joint.type != "continuous" and limit and limit.lower is not None and \
                limit.upper is not None and not limit.lower <= 0.0 <= limit.upper:
            value = (limit.lower + limit.upper) / 2
        values[name] = value
        neutral.append(name)
    for name, joint in movable.items():  # report mimic joints where they are drawn
        if joint.mimic is not None:
            values[name] = values.get(joint.mimic.joint, 0.0) * joint.mimic.multiplier + \
                joint.mimic.offset
    return dict(sorted(values.items())), sorted(neutral)


def cache_key(scope: dict[str, Any], resolution: Any, args: PreviewInput,
              values: dict[str, float], tcp: str | None) -> str:
    from rdsa.preview import RENDER_VERSION

    identity = resolution.model.identity
    request = args.model_dump(mode="json", exclude={"model", "spec", "joints", "angle_unit",
                                                    "image"})
    data = {"scope": scope, "revision": identity.model_revision,
            "urdf": identity.urdf_sha256, "assets": identity.assets_sha256,
            "recipe": identity.recipe_sha256, "render": RENDER_VERSION,
            "pose": {k: round(v, 12) for k, v in values.items()}, "tcp": tcp,
            "request": request}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class Previews:
    """The pictures of one server, by cache key, with the newest kept."""

    def __init__(self, size: int = CACHE) -> None:
        self.size = size
        self._held: OrderedDict[str, tuple[bytes | None, dict[str, Any]]] = OrderedDict()

    def get(self, key: str) -> tuple[bytes | None, dict[str, Any]] | None:
        found = self._held.get(key)
        if found is not None:
            self._held.move_to_end(key)
        return found

    def put(self, key: str, png: bytes | None, picture: dict[str, Any]) -> None:
        self._held[key] = (png, picture)
        while len(self._held) > self.size:
            self._held.popitem(last=False)


def preview(resolution: Any, args: PreviewInput, *, handle: str | None, workspace: str,
            session: str, cache: Previews, issue: Callable[[Held], str],
            locate: Callable[[str], Any] | None = None, renderer: str | None = "auto",
            stop: Callable[[], bool] = lambda: False) -> tuple[Held, list[Diagnostic]]:
    """The preview of a resolution. renderer None: drawing is not available here."""
    from rdsa import preview as drawing

    model = resolution.model
    values, neutral = pose_of(model, args)
    tcps = [f.name for f in model.frames if f.name.endswith(".tcp")]
    tcp = args.tcp or (tcps[-1] if tcps else None)
    if args.tcp and model.frame(args.tcp) is None:
        raise DiagnosticError([Diagnostic(
            code="FRAME_UNKNOWN", path="tcp", entity=args.tcp,
            message=f"{args.tcp} is not a named frame of this model",
            expected=[f.name for f in model.frames][:MAX_FRAMES],
            next_action="Use a name from expected, or leave tcp out.")])
    poses = drawing.named_poses(model, values)
    link = {f.name: f.link for f in model.frames}
    frames = [_frame(name, link[name], m) for name, m in list(poses.items())[:MAX_FRAMES]]
    tcp_pose = next((f for f in frames if f.name == tcp), None)
    diagnostics: list[Diagnostic] = []

    why = None if renderer == "auto" and renderer_ok() else (
        drawing.available() or "no renderer is configured in this server")
    if not args.image:
        why = why or "image: false was asked"
    key = cache_key({"session": session, "workspace": workspace}, resolution, args, values, tcp)
    picture: dict[str, Any] | None = None
    png: bytes | None = None
    cached = False
    if why is None:
        found = cache.get(key)
        if found is not None:
            png, picture = found
            cached = True
        else:
            order = [tcp] if tcp else []
            named = order + [f.name for f in model.frames if f.name not in order and
                             f.name != "world"]
            drawn = drawing.draw(model, drawing.Request(
                values=values, layers=tuple(args.layers), frames=tuple(named),
                width=args.width, height=args.height, view=args.view,
                azimuth_deg=args.azimuth_deg, elevation_deg=args.elevation_deg,
                target_m=args.target_m, distance_m=args.distance_m, locate=locate, stop=stop))
            png = drawn.png
            picture = {"camera": drawn.camera, "triangles": drawn.triangles,
                       "missing": [MissingAsset(link=m.link, role=m.role, uri=m.uri,
                                                reason=m.reason).model_dump()
                                   for m in drawn.missing],
                       "layers": drawn.drawn_layers}
            if len(png) > MAX_PNG_BYTES:
                why = f"the PNG has {len(png)} bytes, more than {MAX_PNG_BYTES}; ask a smaller one"
                png = None
            cache.put(key, png, picture)
    if why is not None and args.image:
        diagnostics.append(Diagnostic(
            code="RUNTIME_RENDERER_UNAVAILABLE", severity="warning", category="environment",
            message=f"no picture was drawn: {why}. The model, pose and frames below are "
                    "still exact",
            next_action="Install numpy in the server's Python to get pictures, or use the "
                        "numbers." if drawing.available() else "Use the numbers: this server "
                        "was started without pictures."))
    missing = [MissingAsset.model_validate(m) for m in (picture or {}).get("missing", [])]
    for m in missing:
        diagnostics.append(Diagnostic(
            code="MESH_MISSING", severity="warning", entity=m.uri, role=f"{m.role} of {m.link}",
            message=f"the {m.role} mesh of {m.link} is not in the picture: {m.reason}",
            next_action="Install the package that holds it; the picture marks it in magenta."))
    status: Literal["complete", "partial", "not_rendered"] = \
        "not_rendered" if png is None else ("partial" if missing else "complete")
    identity = model.identity
    out = PreviewOut(
        status=status, model_handle=handle, model_revision=identity.model_revision,
        urdf_sha256=identity.urdf_sha256, assets_sha256=identity.assets_sha256,
        workspace=workspace, render_version=drawing.RENDER_VERSION, image=None,
        pose=values, neutral=neutral,
        layers=(picture or {}).get("layers", list(args.layers)),
        camera=(picture or {}).get("camera"), tcp=tcp_pose, frames=frames, missing=missing,
        triangles=(picture or {}).get("triangles", {}), cached=cached, description="")
    held = Held(out=out, png=png, resolution=resolution, key=key)
    if png is not None:
        token = issue(held)
        out = out.model_copy(update={"image": ImageOut(
            uri=URI + token, width=args.width, height=args.height, bytes=len(png),
            sha256=hashlib.sha256(png).hexdigest())})
    out = out.model_copy(update={"description": describe(resolution, out, args)})
    held.out = out
    return held, diagnostics


def renderer_ok() -> bool:
    from rdsa.preview import available

    return available() is None


def describe(resolution: Any, out: PreviewOut, args: PreviewInput) -> str:
    """One paragraph a screen reader or a text-only client can use instead of the picture."""
    parts = [r.part or r.id for r in resolution.model.instances]
    moved = {k: v for k, v in out.pose.items() if k not in out.neutral and abs(v) > 0}
    pose = ("all joints neutral" if not moved else "joints " + ", ".join(
        f"{k} {math.degrees(v):.1f}°" if abs(v) <= 2 * math.pi + 1e-9 else f"{k} {v:.3f}"
        for k, v in list(moved.items())[:6]) + (" …" if len(moved) > 6 else ""))
    tcp = (f"; TCP {out.tcp.name} at ({', '.join(f'{v:.4f}' for v in out.tcp.xyz_m)}) m, "
           f"rpy ({', '.join(f'{math.degrees(v):.1f}' for v in out.tcp.rpy_rad)})°"
           if out.tcp else "; no TCP frame")
    view = f"{args.view} view" if args.azimuth_deg is None and args.elevation_deg is None \
        else "custom view"
    state = {"complete": "complete picture", "partial": f"PARTIAL picture: {len(out.missing)} "
             "geometries missing, marked magenta", "not_rendered": "no picture"}[out.status]
    return (f"{' + '.join(parts)}, revision {out.model_revision or 'unpinned'}; {pose}; "
            f"{view}, layers {', '.join(out.layers)}{tcp}; {state}.")
