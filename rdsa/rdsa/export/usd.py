"""OpenUSD stages from a ResolvedModel and the meshes of its URDF bundle (#255).

Layout, in a folder of its own that can be moved anywhere; every reference is relative:

    <name>.usda              root layer: default prim /<Name>, metres, kilograms, Z up;
                             sublayers physics.usda (articulated profile only) over geometry.usda
    layers/geometry.usda     transforms, visual and collision geometry, colours
    layers/physics.usda      rigid bodies, mass, collision and joints (UsdPhysics only)
    assets/<mesh path>.usdc  one layer per mesh file of the bundle, in metres
    names.json               original link, joint and mesh names -> prims ("rdsa.usd-names/1")
    reference/<name>.urdf    the URDF it was made from, for the check of poses

Bodies: a link becomes a rigid body prim, flat under /<Name>, when it has an inertial or is the
child of a moving joint. A massless link reached only by fixed joints is a plain Xform nested in
its nearest body, as Isaac Sim's importer merges fixed joints; a fixed joint between two bodies
stays a FixedJoint. A link above every body (such as world) is a static Xform.

USD joints turn about X, Y or Z of their frame only, so a URDF axis such as 0 -1 0 is aligned
by turning localRot0 and localRot1 alike. Limits are in degrees for revolute joints, as USD
requires. UsdPhysics has no mimic joint: the coupling is kept as rdsa:mimic:* attributes and in
names.json, for a runtime layer (Isaac Sim, #256) to author its own. Nothing is estimated: a
moving link without an inertial stops the articulated profile. No drives are written.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import Geometry, Joint, ResolvedModel

from . import meshload
from .simtree import (
    MOVING,
    ONE,
    Transform,
    align,
    inertia_matrix,
    inverse,
    mul,
    of_origin,
    rotate_inertia,
    tree,
    wxyz,
)

FORMAT = "rdsa.usd-names/1"
Profile = Literal["visual", "articulated"]
Root = Literal["fixed", "floating"]


@dataclass
class Result:
    files: list[str] = field(default_factory=list)
    names: dict = field(default_factory=dict)
    losses: list[dict] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)


def _identifier(name: str, taken: set[str]) -> str:
    from pxr import Tf

    base = Tf.MakeValidIdentifier(name) or "_"
    found, n = base, 1
    while found in taken:
        n += 1
        found = f"{base}_{n}"
    taken.add(found)
    return found


def _set_pose(prim, transform: Transform, scale=None) -> None:
    from pxr import Gf, UsdGeom

    rotation, position = transform
    w, x, y, z = wxyz(rotation)
    xform = UsdGeom.Xformable(prim)
    xform.AddTranslateOp(UsdGeom.XformOp.PrecisionDouble).Set(Gf.Vec3d(*position))
    xform.AddOrientOp(UsdGeom.XformOp.PrecisionDouble).Set(Gf.Quatd(w, x, y, z))
    if scale is not None and tuple(scale) != (1.0, 1.0, 1.0):
        xform.AddScaleOp(UsdGeom.XformOp.PrecisionDouble).Set(Gf.Vec3d(*scale))


def _mesh_layer(bundle: Path, out: Path, relative: str, result: Result) -> tuple[str, bool]:
    """assets/<relative>.usdc with one Mesh per part; gives its path and whether textured."""
    from pxr import Gf, Usd, UsdGeom, Vt

    mesh = meshload.load(bundle, relative)
    path = f"assets/{relative}.usdc"
    target = out / path
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Usd.Stage.CreateNew(str(target))
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    root = UsdGeom.Xform.Define(stage, "/mesh")
    stage.SetDefaultPrim(root.GetPrim())
    for index, part in enumerate(mesh.parts):
        prim = UsdGeom.Mesh.Define(stage, f"/mesh/part{index}")
        prim.CreatePointsAttr(Vt.Vec3fArray([Gf.Vec3f(*p) for p in part.points]))
        prim.CreateFaceVertexCountsAttr(Vt.IntArray([3] * len(part.faces)))
        prim.CreateFaceVertexIndicesAttr(Vt.IntArray([i for face in part.faces for i in face]))
        prim.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
        low = [min(p[i] for p in part.points) for i in range(3)]
        high = [max(p[i] for p in part.points) for i in range(3)]
        prim.CreateExtentAttr(Vt.Vec3fArray([Gf.Vec3f(*low), Gf.Vec3f(*high)]))
        if part.rgba is not None:
            prim.CreateDisplayColorAttr(Vt.Vec3fArray([Gf.Vec3f(*part.rgba[:3])]))
            prim.CreateDisplayOpacityAttr(Vt.FloatArray([part.rgba[3]]))
    stage.GetRootLayer().Save()
    result.files.append(path)
    result.names.setdefault("assets", {})[relative] = {
        "layer": path, "parts": len(mesh.parts), "unit_m": mesh.unit_m,
        "sha256": hashlib.sha256((bundle / relative).read_bytes()).hexdigest()}
    if mesh.textured:
        result.losses.append({"kind": "approximated", "feature": "material.texture",
                              "source_entity": relative,
                              "detail": "textures are not carried; each part keeps its base "
                                        "colour as displayColor"})
    return path, mesh.textured


def _geometry(stage, parent_path: str, geometry: Geometry, index: int, bundle: Path,
              out: Path, assets: dict[str, str], colors: dict, result: Result,
              link: str) -> str | None:
    from pxr import Gf, Sdf, UsdGeom, Vt

    kind = "visuals" if geometry.role == "visual" else "collisions"
    group = UsdGeom.Xform.Define(stage, f"{parent_path}/{kind}")
    if geometry.role == "collision":
        group.CreatePurposeAttr(UsdGeom.Tokens.guide)
    path = f"{parent_path}/{kind}/{'v' if geometry.role == 'visual' else 'c'}{index}"
    size = geometry.size
    color = colors.get(geometry.material or "")
    if geometry.shape == "mesh":
        relative = (geometry.uri or "").removeprefix("file://")
        if "://" in relative or relative.startswith("/"):
            raise DiagnosticError([Diagnostic(
                code="MESH_NOT_RELATIVE", entity=geometry.uri, category="artifact",
                message=f"{geometry.uri} is not a path in the bundle",
                next_action="Export a complete URDF bundle first (allow_incomplete off).")])
        if relative not in assets:
            assets[relative] = _mesh_layer(bundle, out, relative, result)[0]
        prim = UsdGeom.Xform.Define(stage, path)
        # The geometry layer is in layers/, the assets beside it.
        prim.GetPrim().GetReferences().AddReference("../" + assets[relative])
        _set_pose(prim.GetPrim(), of_origin(geometry.origin), geometry.scale)
    elif geometry.shape == "box":
        prim = UsdGeom.Cube.Define(stage, path)
        prim.CreateSizeAttr(1.0)
        _set_pose(prim.GetPrim(), of_origin(geometry.origin), size["size"])
        prim.CreateExtentAttr(Vt.Vec3fArray([Gf.Vec3f(-.5, -.5, -.5), Gf.Vec3f(.5, .5, .5)]))
    elif geometry.shape in ("cylinder", "capsule"):
        schema = UsdGeom.Cylinder if geometry.shape == "cylinder" else UsdGeom.Capsule
        prim = schema.Define(stage, path)
        prim.CreateRadiusAttr(size["radius"][0])
        prim.CreateHeightAttr(size["length"][0])
        prim.CreateAxisAttr(UsdGeom.Tokens.z)
        _set_pose(prim.GetPrim(), of_origin(geometry.origin))
    elif geometry.shape == "sphere":
        prim = UsdGeom.Sphere.Define(stage, path)
        prim.CreateRadiusAttr(size["radius"][0])
        _set_pose(prim.GetPrim(), of_origin(geometry.origin))
    else:
        result.losses.append({"kind": "unsupported", "feature": f"geometry.{geometry.shape}",
                              "source_entity": link, "detail": "no geometry written"})
        return None
    if color is not None and geometry.role == "visual" and geometry.shape != "mesh":
        UsdGeom.Gprim(prim.GetPrim()).CreateDisplayColorAttr(
            Vt.Vec3fArray([Gf.Vec3f(*color[:3])]))
    prim.GetPrim().CreateAttribute("rdsa:sourceLink", Sdf.ValueTypeNames.String).Set(link)
    return path


def bodies_of(model: ResolvedModel) -> set[str]:
    shape = tree(model)
    found = set()
    for name, link in shape.links.items():
        joint = shape.parent_joint.get(name)
        if link.inertial is not None or (joint is not None and joint.type in MOVING):
            found.add(name)
    return found


def write(model: ResolvedModel, bundle: Path, out: Path, name: str, *,
          profile: Profile = "articulated", root: Root = "fixed",
          colors: dict[str, tuple[float, ...]] | None = None,
          reference: str | None = None) -> Result:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

    colors = colors or {}
    result = Result()
    shape = tree(model)
    bodies = bodies_of(model)
    problems = [Diagnostic(code="JOINT_TYPE_UNSUPPORTED", entity=j.name, category="input",
                           observed=j.type, message=f"{j.type} joints are not exported to USD",
                           next_action="Use revolute, prismatic or fixed.")
                for j in model.joints if j.type in ("planar", "floating")]
    if profile == "articulated":
        for link in sorted(bodies):
            joint = shape.parent_joint.get(link)
            inertial = shape.links[link].inertial
            if inertial is None:
                problems.append(Diagnostic(
                    code="INERTIAL_MISSING", entity=link, category="input",
                    message=f"{link} moves (joint {joint.name if joint else '-'}) but has no "
                            "mass or inertia",
                    next_action="Give the link an inertial, or export the visual profile."))
            elif inertial.mass_kg <= 0:
                problems.append(Diagnostic(
                    code="INERTIAL_MASS_NOT_POSITIVE", entity=link, category="input",
                    observed=inertial.mass_kg, unit="kg",
                    message=f"{link} is a rigid body with mass {inertial.mass_kg} kg",
                    next_action="Give the link a positive mass, or export the visual profile."))
    if problems:
        raise DiagnosticError(problems)

    out.mkdir(parents=True, exist_ok=True)
    (out / "layers").mkdir(exist_ok=True)
    taken: set[str] = set()
    robot = _identifier(name, taken)
    world = shape.world_at()

    # Where each link goes: its own prim (body or static), or nested in its body.
    owner: dict[str, str | None] = {}  # link -> body it is merged into (None: top level)
    for link in shape.order():
        joint = shape.parent_joint.get(link)
        if link in bodies or joint is None:
            owner[link] = None
        else:
            parent = joint.parent
            owner[link] = parent if parent in bodies else owner[parent]
    prims: dict[str, str] = {}
    local: dict[str, Transform] = {}
    children_taken: dict[str, set[str]] = {}
    for link in shape.order():
        body = owner[link]
        if body is None:
            prims[link] = f"/{robot}/{_identifier(link, taken)}"
            local[link] = world[link]
        else:
            parent_prim = prims[body]
            names = children_taken.setdefault(parent_prim, {"visuals", "collisions"})
            prims[link] = f"{parent_prim}/{_identifier(link, names)}"
            local[link] = mul(inverse(world[body]), world[link])

    geometry_layer = out / "layers" / "geometry.usda"
    stage = Usd.Stage.CreateNew(str(geometry_layer))
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    top = UsdGeom.Xform.Define(stage, f"/{robot}")
    stage.SetDefaultPrim(top.GetPrim())
    assets: dict[str, str] = {}
    links_out: dict[str, dict] = {}
    for link in shape.order():
        prim = UsdGeom.Xform.Define(stage, prims[link])
        _set_pose(prim.GetPrim(), local[link])
        prim.GetPrim().CreateAttribute("rdsa:sourceLink", Sdf.ValueTypeNames.String).Set(link)
        merged = owner[link]
        kind = "body" if link in bodies else ("merged" if merged else "static")
        links_out[link] = {"prim": prims[link], "kind": kind}
        if merged:
            links_out[link]["merged_into"] = prims[merged]
        for index, geometry in enumerate(shape.links[link].geometry):
            _geometry(stage, prims[link], geometry, index, bundle, out, assets, colors, result,
                      link)
    stage.GetRootLayer().Save()
    result.files.append("layers/geometry.usda")

    joints_out: dict[str, dict] = {}
    approximations: dict[str, str] = {}
    sublayers = ["./layers/geometry.usda"]
    if profile == "articulated":
        sublayers.insert(0, "./layers/physics.usda")
        physics = Usd.Stage.CreateNew(str(out / "layers" / "physics.usda"))
        UsdGeom.SetStageMetersPerUnit(physics, 1.0)
        UsdGeom.SetStageUpAxis(physics, UsdGeom.Tokens.z)
        UsdPhysics.SetStageKilogramsPerUnit(physics, 1.0)
        over = physics.OverridePrim(f"/{robot}")
        physics.SetDefaultPrim(over)
        UsdPhysics.ArticulationRootAPI.Apply(over)
        for link in sorted(bodies):
            prim = physics.OverridePrim(prims[link])
            UsdPhysics.RigidBodyAPI.Apply(prim)
            inertial = shape.links[link].inertial
            assert inertial is not None
            mass = UsdPhysics.MassAPI.Apply(prim)
            mass.CreateMassAttr(inertial.mass_kg)
            r, p = of_origin(inertial.origin)
            mass.CreateCenterOfMassAttr(Gf.Vec3f(*p))
            diagonal, axes = _principal(rotate_inertia(r, inertia_matrix(inertial.inertia)))
            mass.CreateDiagonalInertiaAttr(Gf.Vec3f(*diagonal))
            w, x, y, z = wxyz(axes)
            mass.CreatePrincipalAxesAttr(Gf.Quatf(w, x, y, z))
        collision_meshes = 0
        for link in shape.order():
            for index, geometry in enumerate(shape.links[link].geometry):
                if geometry.role != "collision" or geometry.shape == "none":
                    continue
                prim = physics.OverridePrim(f"{prims[link]}/collisions/c{index}")
                UsdPhysics.CollisionAPI.Apply(prim)
                if geometry.shape == "mesh":
                    collision_meshes += 1
                    approximations[f"{prims[link]}/collisions/c{index}"] = "convexHull"
                    UsdPhysics.MeshCollisionAPI.Apply(prim).CreateApproximationAttr(
                        UsdPhysics.Tokens.convexHull)
        if collision_meshes:
            result.losses.append({
                "kind": "approximated", "feature": "geometry.mesh.collision",
                "source_entity": f"{collision_meshes} collision meshes",
                "detail": "a moving rigid body in PhysX collides with the convex hull of each "
                          "collision mesh (UsdPhysics approximation convexHull)"})
        UsdGeom.Scope.Define(physics, f"/{robot}/joints")
        joint_names: set[str] = set()
        for link in shape.order():
            joint = shape.parent_joint.get(link)
            if joint is None:
                continue
            entry = _joint(physics, robot, joint, link, bodies, owner, prims, world, shape,
                           joint_names, root)
            joints_out[joint.name] = entry
        if root == "fixed" and shape.root in bodies:
            # The root link is a body and no joint holds it: fix it to the world, as the
            # URDF's root is, or PhysX lets the whole articulation fall.
            anchor_name = f"{shape.root}_world"
            path = f"/{robot}/joints/{_identifier(anchor_name, joint_names)}"
            anchor_joint = UsdPhysics.FixedJoint.Define(physics, path)
            anchor_joint.CreateBody1Rel().SetTargets([Sdf.Path(prims[shape.root])])
            anchor_joint.CreateLocalPos0Attr(Gf.Vec3f(0, 0, 0))
            anchor_joint.CreateLocalRot0Attr(Gf.Quatf(1, 0, 0, 0))
            anchor_joint.CreateLocalPos1Attr(Gf.Vec3f(0, 0, 0))
            anchor_joint.CreateLocalRot1Attr(Gf.Quatf(1, 0, 0, 0))
            joints_out[anchor_name] = {"type": "fixed", "parent": None, "child": shape.root,
                                       "prim": path, "body0": None,
                                       "body1": prims[shape.root], "world": True,
                                       "detail": "added: the root link is fixed to the world"}
        physics.GetRootLayer().Save()
        result.files.append("layers/physics.usda")
    else:
        for joint in model.joints:
            joints_out[joint.name] = {"prim": None, "type": joint.type,
                                      "detail": "visual profile: no joints are authored"}

    root_layer = Sdf.Layer.CreateNew(str(out / f"{name}.usda"))
    root_layer.subLayerPaths = sublayers
    root_layer.defaultPrim = robot
    root_layer.pseudoRoot.SetInfo("metersPerUnit", 1.0)
    root_layer.pseudoRoot.SetInfo("upAxis", "Z")
    root_layer.pseudoRoot.SetInfo("kilogramsPerUnit", 1.0)
    root_layer.documentation = (f"{name}: made by RDSA from model revision "
                                f"{model.identity.model_revision}; profile {profile}")
    root_layer.Save()
    result.files.insert(0, f"{name}.usda")
    if reference is not None:
        (out / "reference").mkdir(exist_ok=True)
        (out / "reference" / f"{name}.urdf").write_text(reference, encoding="utf-8")
        result.files.append(f"reference/{name}.urdf")

    anchor = next((e["prim"] for e in joints_out.values() if e.get("world")), None)
    # The topmost body: the one attached to the world, or that floats.
    top_bodies = [link for link in shape.order() if link in bodies
                  and not any(a in bodies for a in _ancestors(shape, link))]
    result.assumptions += [
        "Units: metres, kilograms, Z up. Revolute limits are in degrees in USD, radians in "
        "names.json.",
        "Collision geometry has purpose guide, so it is not rendered.",
        "UsdPhysics only: no drives, gains, damping or friction, and no PhysX schemas.",
        "Mimic couplings are rdsa:mimic:* attributes; no USD runtime enforces them yet.",
        f"Profile {profile}" + (": no physics is authored, so no simulator can be claimed to "
                                "work with it." if profile == "visual" else "."),
    ]
    result.names = {
        "schema": FORMAT, "stage": f"{name}.usda", "default_prim": f"/{robot}",
        "profile": profile,
        "units": {"meters_per_unit": 1.0, "kilograms_per_unit": 1.0,
                  "angle": "deg in USD, rad in names.json", "up_axis": "Z"},
        "articulation_root": f"/{robot}" if profile == "articulated" else None,
        "root_link": prims[top_bodies[0]] if top_bodies else None,
        "root_attachment": ({"kind": "fixed", "joint": anchor} if root == "fixed"
                            else {"kind": "floating"}),
        "collision_approximations": dict(sorted(approximations.items())),
        "links": links_out, "joints": joints_out,
        "assets": result.names.get("assets", {}),
        "reference": f"reference/{name}.urdf" if reference is not None else None,
        "identity": model.identity.model_dump(mode="json"),
        "losses": result.losses, "assumptions": result.assumptions,
    }
    result.names["stage_digest"] = _digest(out, result.files)
    (out / "names.json").write_text(json.dumps(result.names, indent=2) + "\n",
                                    encoding="utf-8")
    result.files.append("names.json")
    result.files.sort()
    return result


def _ancestors(shape, link: str) -> list[str]:
    found = []
    while link in shape.parent_joint:
        link = shape.parent_joint[link].parent
        found.append(link)
    return found


def _digest(out: Path, files: list[str]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.encode() + b"\0" + hashlib.sha256((out / path).read_bytes())
                      .hexdigest().encode() + b"\n")
    return digest.hexdigest()


def _principal(tensor) -> tuple[tuple[float, float, float], tuple]:
    """Eigenvalues and a right-handed rotation whose columns are the principal axes."""
    import numpy

    values, vectors = numpy.linalg.eigh(numpy.array(tensor, dtype=float))
    if numpy.linalg.det(vectors) < 0:
        vectors[:, 2] *= -1
    low, middle, high = (float(v) for v in values)
    return (low, middle, high), tuple(tuple(float(v) for v in row) for row in vectors)


def _joint(stage, robot, joint: Joint, link, bodies, owner, prims, world, shape, taken, root):
    """The USD joint into link, or how its fixed joint is merged."""
    from pxr import Gf, Sdf, UsdPhysics

    entry: dict = {"type": joint.type, "parent": joint.parent, "child": link}
    if link not in bodies:
        entry |= {"prim": None, "merged_into": prims[owner[link]] if owner[link] else None}
        return entry
    # The body this one hangs from, and the joint frame in it.
    ancestor: str | None = joint.parent
    while ancestor is not None and ancestor not in bodies:
        up = shape.parent_joint.get(ancestor)
        ancestor = up.parent if up is not None else None
    parent_world = world[ancestor] if ancestor is not None else ONE
    if ancestor is None and root == "floating" and joint.type == "fixed":
        entry |= {"prim": None, "detail": "the requested floating root: not attached"}
        return entry
    frame = mul(mul(inverse(parent_world), world[joint.parent]), of_origin(joint.origin))
    token, aligned = "X", ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    if joint.type in MOVING:
        token, aligned = align(joint.axis or (1.0, 0.0, 0.0))
    rot0 = mul(frame, (aligned, (0.0, 0.0, 0.0)))
    path = f"/{robot}/joints/{_identifier(joint.name, taken)}"
    if joint.type in ("revolute", "continuous"):
        usd = UsdPhysics.RevoluteJoint.Define(stage, path)
    elif joint.type == "prismatic":
        usd = UsdPhysics.PrismaticJoint.Define(stage, path)
    else:
        usd = UsdPhysics.FixedJoint.Define(stage, path)
    if ancestor is not None:
        usd.CreateBody0Rel().SetTargets([Sdf.Path(prims[ancestor])])
    usd.CreateBody1Rel().SetTargets([Sdf.Path(prims[link])])
    w, x, y, z = wxyz(rot0[0])
    usd.CreateLocalPos0Attr(Gf.Vec3f(*rot0[1]))
    usd.CreateLocalRot0Attr(Gf.Quatf(w, x, y, z))
    w, x, y, z = wxyz(aligned)
    usd.CreateLocalPos1Attr(Gf.Vec3f(0, 0, 0))
    usd.CreateLocalRot1Attr(Gf.Quatf(w, x, y, z))
    prim = usd.GetPrim()
    prim.CreateAttribute("rdsa:sourceJoint", Sdf.ValueTypeNames.String).Set(joint.name)
    entry |= {"prim": path, "body0": prims[ancestor] if ancestor else None,
              "body1": prims[link], "world": ancestor is None}
    if joint.type in MOVING:
        usd.CreateAxisAttr(token)
        entry |= {"axis": list(joint.axis or (1.0, 0.0, 0.0)), "axis_token": token}
        limit = joint.limit
        if joint.type != "continuous" and limit and limit.lower is not None \
                and limit.upper is not None:
            scale = 180.0 / math.pi if joint.type == "revolute" else 1.0
            usd.CreateLowerLimitAttr(limit.lower * scale)
            usd.CreateUpperLimitAttr(limit.upper * scale)
            entry |= {"lower": limit.lower, "upper": limit.upper}
    if joint.mimic is not None:
        for key, value, kind in (("joint", joint.mimic.joint, Sdf.ValueTypeNames.String),
                                 ("multiplier", joint.mimic.multiplier,
                                  Sdf.ValueTypeNames.Double),
                                 ("offset", joint.mimic.offset, Sdf.ValueTypeNames.Double)):
            prim.CreateAttribute(f"rdsa:mimic:{key}", kind).Set(value)
        entry["mimic"] = {"joint": joint.mimic.joint, "multiplier": joint.mimic.multiplier,
                          "offset": joint.mimic.offset}
    return entry
