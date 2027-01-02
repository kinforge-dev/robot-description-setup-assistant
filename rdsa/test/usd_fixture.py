# ruff: noqa: E501  (the URDF of the fixture is easier to read on one line per element)
"""A stand-in for the usd_stage target of #255, for the Isaac tests only.

It writes the layout agreed with #255 (names.json "rdsa.usd-names/1", a root layer with the
bodies flat under the default prim, UsdPhysics joints, a fixed joint to the world for a fixed
base) for URDFs whose joints have an xyz origin, no rpy, and an axis along x, y or z. It is not
the exporter: tests of the Isaac layer and its checks need a stage, not a converter.
"""
from __future__ import annotations

import json
import types
from pathlib import Path

from rdsa.targets import ExportJob, ExportOutput, Options

ARM = """<robot name="arm">
  <link name="base_link"><inertial><mass value="4"/><inertia ixx="1" iyy="1" izz="1" ixy="0" ixz="0" iyz="0"/></inertial></link>
  <link name="upper"><inertial><mass value="2"/><inertia ixx="1" iyy="1" izz="1" ixy="0" ixz="0" iyz="0"/></inertial></link>
  <link name="fore"><inertial><mass value="1"/><inertia ixx="1" iyy="1" izz="1" ixy="0" ixz="0" iyz="0"/></inertial></link>
  <link name="finger_a"><inertial><mass value="0.1"/><inertia ixx="1" iyy="1" izz="1" ixy="0" ixz="0" iyz="0"/></inertial></link>
  <link name="finger_b"><inertial><mass value="0.1"/><inertia ixx="1" iyy="1" izz="1" ixy="0" ixz="0" iyz="0"/></inertial></link>
  <link name="tool0"/>
  <joint name="shoulder" type="revolute"><parent link="base_link"/><child link="upper"/>
    <origin xyz="0 0 0.3"/><axis xyz="0 0 1"/><limit lower="-3" upper="3" effort="100" velocity="2"/></joint>
  <joint name="elbow" type="revolute"><parent link="upper"/><child link="fore"/>
    <origin xyz="0 0 0.5"/><axis xyz="0 1 0"/><limit lower="-2" upper="2" effort="50" velocity="2"/></joint>
  <joint name="flange" type="fixed"><parent link="fore"/><child link="tool0"/><origin xyz="0 0 0.4"/></joint>
  <joint name="finger_a_joint" type="prismatic"><parent link="fore"/><child link="finger_a"/>
    <origin xyz="0 0.02 0.4"/><axis xyz="0 1 0"/><limit lower="0" upper="0.04" effort="20" velocity="0.1"/></joint>
  <joint name="finger_b_joint" type="prismatic"><parent link="fore"/><child link="finger_b"/>
    <origin xyz="0 -0.02 0.4"/><axis xyz="0 1 0"/><limit lower="-0.04" upper="0" effort="20" velocity="0.1"/>
    <mimic joint="finger_a_joint" multiplier="-1" offset="0"/></joint>
</robot>"""


class UsdOptions(Options):
    profile: str = "articulated"
    root: str = "fixed"


def export_usd(job: ExportJob) -> ExportOutput:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics

    model, name = job.model, job.model.name
    folder = job.destination / name
    folder.mkdir(parents=True)
    stage = Usd.Stage.CreateNew(str(folder / f"{name}.usda"))
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    top = UsdGeom.Xform.Define(stage, f"/{name}").GetPrim()
    stage.SetDefaultPrim(top)
    UsdPhysics.ArticulationRootAPI.Apply(top)
    children = {j.child: j for j in model.joints}
    root = next(link.name for link in model.links if link.name not in children)

    def position(link: str) -> tuple[float, float, float]:
        x = y = z = 0.0
        while link in children:
            joint = children[link]
            x, y, z = x + joint.origin.xyz[0], y + joint.origin.xyz[1], z + joint.origin.xyz[2]
            link = joint.parent
        return x, y, z

    links, joints = {}, {}
    merged = {}
    for link in model.links:
        joint = children.get(link.name)
        if link.inertial is None and joint is not None and joint.type == "fixed":
            merged[link.name] = f"/{name}/{joint.parent}"
            prim = UsdGeom.Xform.Define(stage, f"/{name}/{joint.parent}/{link.name}")
            prim.AddTranslateOp().Set(Gf.Vec3d(*joint.origin.xyz))
            links[link.name] = str(prim.GetPath())
            continue
        prim = UsdGeom.Xform.Define(stage, f"/{name}/{link.name}")
        prim.AddTranslateOp().Set(Gf.Vec3d(*position(link.name)))
        UsdPhysics.RigidBodyAPI.Apply(prim.GetPrim())
        mass = UsdPhysics.MassAPI.Apply(prim.GetPrim())
        if link.inertial is not None:
            mass.CreateMassAttr(link.inertial.mass_kg)
        links[link.name] = str(prim.GetPath())
    UsdGeom.Scope.Define(stage, f"/{name}/joints")
    for joint in model.joints:
        if joint.child in merged:
            joints[joint.name] = {"prim": None, "type": joint.type,
                                  "merged_into": merged[joint.child]}
            continue
        path = f"/{name}/joints/{joint.name}"
        kind = {"revolute": UsdPhysics.RevoluteJoint, "continuous": UsdPhysics.RevoluteJoint,
                "prismatic": UsdPhysics.PrismaticJoint}.get(joint.type, UsdPhysics.FixedJoint)
        usd = kind.Define(stage, path)
        usd.CreateBody0Rel().SetTargets([Sdf.Path(links[joint.parent])])
        usd.CreateBody1Rel().SetTargets([Sdf.Path(links[joint.child])])
        usd.CreateLocalPos0Attr(Gf.Vec3f(*joint.origin.xyz))
        usd.CreateLocalPos1Attr(Gf.Vec3f(0, 0, 0))
        token = None
        if joint.axis is not None:
            token = "XYZ"[[abs(v) for v in joint.axis].index(1.0)]
            usd.CreateAxisAttr(token)
        lower = joint.limit.lower if joint.limit else None
        upper = joint.limit.upper if joint.limit else None
        entry = {"prim": path, "type": joint.type, "axis": list(joint.axis or ()),
                 "axis_token": token, "lower": lower, "upper": upper, "mimic": None}
        if joint.mimic is not None:
            entry["mimic"] = {"joint": joint.mimic.joint, "multiplier": joint.mimic.multiplier,
                              "offset": joint.mimic.offset}
            for key, value in entry["mimic"].items():
                usd.GetPrim().CreateAttribute(
                    f"rdsa:mimic:{key}",
                    Sdf.ValueTypeNames.String if key == "joint" else Sdf.ValueTypeNames.Float
                ).Set(value)
        joints[joint.name] = entry
    attachment: dict = {"kind": "floating"}
    if job.options.root == "fixed":  # type: ignore[attr-defined]
        fixed = UsdPhysics.FixedJoint.Define(stage, f"/{name}/joints/world_fixed")
        fixed.CreateBody1Rel().SetTargets([Sdf.Path(links[root])])
        attachment = {"kind": "fixed", "joint": str(fixed.GetPath())}
    stage.GetRootLayer().Save()
    (folder / "names.json").write_text(json.dumps({
        "schema": "rdsa.usd-names/1", "stage": f"{name}.usda",
        "links": {k: {"prim": v, "kind": "merged" if k in merged else "body"}
                  for k, v in links.items()},
        "joints": joints, "articulation_root": f"/{name}", "root_link": links[root],
        "root_attachment": attachment, "assets": {}, "collision_approximations": {},
        "units": {"meters_per_unit": 1.0, "kilograms_per_unit": 1.0,
                  "angle": "deg in USD, rad in names.json"},
    }, indent=1), encoding="utf-8")
    return ExportOutput(files=(f"{name}/{name}.usda", f"{name}/names.json"),
                        entry=f"{name}/{name}.usda")


def install(monkeypatch) -> None:
    """Use the real usd_stage exporter of #255 where its runtime is here; else this stand-in."""
    try:
        import rdsa.targets.simulators  # noqa: F401
        return
    except ImportError:
        pass
    module = types.ModuleType("rdsa.targets.simulators")
    module.UsdOptions = UsdOptions  # type: ignore[attr-defined]
    module.export_usd = export_usd  # type: ignore[attr-defined]
    monkeypatch.setitem(__import__("sys").modules, "rdsa.targets.simulators", module)


def source(urdf: str = ARM):
    return types.SimpleNamespace(urdf=urdf, assembly=None)


def stage_folder(destination: Path) -> Path:
    return next(p for p in destination.iterdir() if (p / "names.json").is_file())
