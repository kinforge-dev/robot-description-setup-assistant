"""Load an RDSA Gazebo model in a fresh, headless Gazebo Harmonic world and report what it has
(#254). Runs in the Python that has Gazebo's bindings (gz.sim8, sdformat14, gz.math7), usually
the system python3 of Ubuntu 24.04, and imports nothing of rdsa:

    python3 gazebo_runner.py REQUEST.json RESULT.json

REQUEST: {"models": "<folder holding the model directory>", "name": ..., "world": "<scratch
folder>", "vectors": [{"label": ..., "values": {joint: q}}], "steps": N, "drive": joint|null}.

The model is found only through GZ_SIM_RESOURCE_PATH=<models> and included as model://<name>,
so a file it names outside its own folder is not found. Three passes, each a new server:

1. SDFormat: load the world with libsdformat, which resolves the include, and list every link,
   joint (type, parent, child, axis, limits, mimic) and frame (attached link, pose in it);
2. kinematics, gravity off: for each joint vector, reset every joint (mimic joints from the
   <mimic> of the loaded model, never from RDSA's reference), step once and read every link's
   world pose and every joint's position; and each link's collision bounding box at zero, in the
   link's own frame (Gazebo's world box turns only two corners of it);
3. simulation, gravity on: from zero, drive one joint at a constant velocity for N steps and
   record the mounted root's pose, the driven joint and whether the state stays finite.

Poses are x y z, then the quaternion x y z w, in the world, which is the model's root frame.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

WORLD = """<?xml version="1.0"?>
<sdf version="1.11">
  <world name="rdsa_check">
    <physics name="rdsa" type="ignored">
      <max_step_size>{step}</max_step_size>
      <real_time_factor>0</real_time_factor>
    </physics>
    <gravity>{gravity}</gravity>
    <plugin filename="gz-sim-physics-system" name="gz::sim::systems::Physics">
      <engine><filename>{engine}</filename></engine>
    </plugin>
    <include><uri>model://{name}</uri><name>{name}</name></include>
  </world>
</sdf>
"""
STEP_S = 0.001


def _version(package: str) -> str | None:
    try:
        out = subprocess.run(["dpkg-query", "-W", "-f=${Version}", package],
                             capture_output=True, text=True, timeout=20,
                              check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def _engine() -> str:
    """The DART plugin of gz-physics 7: its unversioned link is only in the -dev package."""
    for folder in ("/usr/lib/x86_64-linux-gnu/gz-physics-7/engine-plugins",
                   "/usr/lib/aarch64-linux-gnu/gz-physics-7/engine-plugins"):
        path = Path(folder)
        if path.is_dir():
            found = sorted((p.name for p in path.glob("libgz-physics7-dartsim-plugin.so*")),
                           key=len)
            if found:
                return found[0]
    return "gz-physics-dartsim-plugin"


def _pose(p) -> list[float]:
    return [p.pos().x(), p.pos().y(), p.pos().z(),
            p.rot().x(), p.rot().y(), p.rot().z(), p.rot().w()]


def _world(request: dict, gravity: str, label: str) -> str:
    path = Path(request["world"]) / f"{label}.sdf"
    path.write_text(WORLD.format(step=STEP_S, gravity=gravity, engine=_engine(),
                                 name=request["name"]))
    return str(path)


def inventory(request: dict) -> dict:
    import sdformat14 as sdf

    root = sdf.Root()
    errors: list[str] = []
    config = sdf.ParserConfig()
    config.add_uri_path("model://", request["models"])  # the only place a model is found
    try:
        root.load(_world(request, "0 0 0", "sdformat"), config)
    except sdf.SDFErrorsException as error:
        listed = getattr(error, "errors", None)
        listed = listed() if callable(listed) else listed
        errors = [str(e) for e in listed] if listed else [str(error)]
    found: dict = {"errors": errors, "links": {}, "joints": {}, "frames": {}}
    world = root.world_by_index(0) if root.world_count() else None
    model = world.model_by_name(request["name"]) if world is not None else None
    if model is None:
        found["errors"].append(f"the model {request['name']} is not in the loaded world")
        return found
    for i in range(model.link_count()):
        link = model.link_by_index(i)
        inertial = link.inertial()
        found["links"][link.name()] = {
            "mass_kg": inertial.mass_matrix().mass(),
            "inertial_pose": _pose(inertial.pose()),
            "collisions": link.collision_count(), "visuals": link.visual_count(),
            "meshes": [link.collision_by_index(c).geometry().mesh_shape().uri()
                       for c in range(link.collision_count())
                       if link.collision_by_index(c).geometry().mesh_shape() is not None]
            + [link.visual_by_index(v).geometry().mesh_shape().uri()
               for v in range(link.visual_count())
               if link.visual_by_index(v).geometry().mesh_shape() is not None]}
    for i in range(model.joint_count()):
        joint = model.joint_by_index(i)
        entry = {"type": str(joint.type()).split(".")[-1].lower(),
                 "parent": joint.parent_name(), "child": joint.child_name()}
        axis = joint.axis(0)
        if axis is not None:
            xyz = axis.xyz()
            entry |= {"axis": [xyz.x(), xyz.y(), xyz.z()], "lower": axis.lower(),
                      "upper": axis.upper()}
            mimic = axis.mimic() if hasattr(axis, "mimic") else None
            if mimic is not None:
                entry["mimic"] = {"joint": mimic.joint(), "multiplier": mimic.multiplier(),
                                  "offset": mimic.offset(), "reference": mimic.reference()}
        found["joints"][joint.name()] = entry
    for i in range(model.frame_count()):
        frame = model.frame_by_index(i)
        attached = frame.attached_to()
        try:
            body = frame.resolve_attached_to_body() if hasattr(
                frame, "resolve_attached_to_body") else attached
        except Exception:
            body = attached
        if isinstance(body, tuple):
            body = body[-1]
        try:
            pose = frame.semantic_pose().resolve(body)
            found["frames"][frame.name()] = {"attached_to": body, "pose": _pose(pose)}
        except Exception as error:
            found["frames"][frame.name()] = {"attached_to": body, "error": str(error)}
    return found


def _joint_values(names: dict, mimics: dict, values: dict) -> dict[str, float]:
    """Every joint's value: the given ones, and each mimic joint from its own <mimic>."""
    out = {name: float(values.get(name, 0.0)) for name in names}
    for _ in range(len(mimics) + 1):  # a chain of mimics settles in as many passes
        for name, mimic in mimics.items():
            source = out.get(mimic["joint"], 0.0)
            out[name] = mimic["offset"] + mimic["multiplier"] * (source - mimic.get(
                "reference", 0.0))
    return out


def kinematics(request: dict, found: dict) -> dict:
    import gz.math7  # noqa: F401 - registers the Pose3d type with pybind11
    import gz.sim8 as gs

    vectors = request["vectors"]
    moving = {n: j for n, j in found["joints"].items()
              if j["type"] in ("revolute", "continuous", "prismatic")}
    mimics = {n: j["mimic"] for n, j in moving.items() if j.get("mimic")}
    state: dict = {"n": 0, "rows": [], "boxes": {}, "errors": []}
    fixture = gs.TestFixture(_world(request, "0 0 0", "kinematics"))

    def model_of(ecm):
        world = gs.World(gs.world_entity(ecm))
        return gs.Model(world.model_by_name(ecm, request["name"]))

    def pre(info, ecm):
        n = state["n"]
        if n >= len(vectors):
            return
        model = model_of(ecm)
        values = _joint_values(moving, mimics, vectors[n]["values"])
        state["commanded"] = values
        for name, q in values.items():
            joint = gs.Joint(model.joint_by_name(ecm, name))
            joint.reset_position(ecm, [q])
            joint.reset_velocity(ecm, [0.0])
        for entity in model.links(ecm):
            gs.Link(entity).enable_bounding_box_checks(ecm, True)
        for entity in model.joints(ecm):
            gs.Joint(entity).enable_position_check(ecm, True)

    def post(info, ecm):
        n = state["n"]
        state["n"] += 1
        if n >= len(vectors):
            return
        model = model_of(ecm)
        links = {}
        for entity in model.links(ecm):
            link = gs.Link(entity)
            pose = link.world_pose(ecm)
            links[link.name(ecm)] = _pose(pose) if pose is not None else None
            if n == 0:
                box = link.axis_aligned_box(ecm)  # in the link frame
                if box is not None:
                    low, high = box.min(), box.max()
                    state["boxes"][link.name(ecm)] = [[low.x(), low.y(), low.z()],
                                                      [high.x(), high.y(), high.z()]]
        positions = {}
        for entity in model.joints(ecm):
            joint = gs.Joint(entity)
            value = joint.position(ecm)
            positions[joint.name(ecm)] = list(value) if value else []
        state["rows"].append({"label": vectors[n]["label"], "links": links,
                              "positions": positions, "commanded": state.get("commanded")})

    fixture.on_pre_update(pre)
    fixture.on_post_update(post)
    fixture.finalize()
    fixture.server().run(True, len(vectors) + 1, False)
    return {"rows": state["rows"], "boxes": state["boxes"]}


def simulation(request: dict, found: dict) -> dict:
    import gz.math7  # noqa: F401
    import gz.sim8 as gs

    drive = request.get("drive")
    steps = int(request.get("steps", 500))
    speed = float(request.get("speed", 0.5))
    state: dict = {"n": 0, "start": None, "trace": [], "finite": True}
    fixture = gs.TestFixture(_world(request, "0 0 -9.81", "simulation"))

    def model_of(ecm):
        world = gs.World(gs.world_entity(ecm))
        return gs.Model(world.model_by_name(ecm, request["name"]))

    def pre(info, ecm):
        model = model_of(ecm)
        if state["n"] == 0:
            for entity in model.joints(ecm):
                gs.Joint(entity).enable_position_check(ecm, True)
        if drive:
            gs.Joint(model.joint_by_name(ecm, drive)).set_velocity(ecm, [speed])

    def post(info, ecm):
        model = model_of(ecm)
        state["n"] += 1
        poses = {}
        for entity in model.links(ecm):
            link = gs.Link(entity)
            pose = link.world_pose(ecm)
            poses[link.name(ecm)] = _pose(pose) if pose is not None else None
        positions = {}
        for entity in model.joints(ecm):
            joint = gs.Joint(entity)
            value = joint.position(ecm)
            positions[joint.name(ecm)] = list(value) if value else []
        values = [v for p in poses.values() if p for v in p] + [
            v for p in positions.values() for v in p]
        if not all(math.isfinite(v) for v in values):
            state["finite"] = False
        if state["start"] is None:
            state["start"] = {"links": poses, "positions": positions}
        if state["n"] % 100 == 0 or state["n"] == steps:
            state["trace"].append({"step": state["n"], "time_s": round(state["n"] * STEP_S, 6),
                                   "links": poses, "positions": positions})

    fixture.on_pre_update(pre)
    fixture.on_post_update(post)
    fixture.finalize()
    fixture.server().run(True, steps, False)
    return {"steps": steps, "step_s": STEP_S, "drive": drive, "speed": speed,
            "start": state["start"], "trace": state["trace"], "finite": state["finite"]}


def main() -> int:
    request = json.loads(Path(sys.argv[1]).read_text())
    os.environ["GZ_SIM_RESOURCE_PATH"] = request["models"]
    result: dict = {"versions": {
        "gz-sim": _version("libgz-sim8"), "sdformat": _version("libsdformat14"),
        "gz-physics": _version("libgz-physics7"),
        "physics_engine": f"dartsim ({_version('libgz-physics7-dartsim')})",
        "python": sys.version.split()[0]}}
    try:
        found = inventory(request)
        result["inventory"] = found
        if not found["errors"] and request.get("kinematics", True):
            result["kinematics"] = kinematics(request, found)
        if not found["errors"] and request.get("simulation", True):
            result["simulation"] = simulation(request, found)
    except Exception as error:
        result["error"] = f"{type(error).__name__}: {error}"
    Path(sys.argv[2]).write_text(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
