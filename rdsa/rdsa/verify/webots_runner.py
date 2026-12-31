"""Run inside Webots as the controller of a probe robot (webots_model.py writes the world).

Plain Python with Webots' controller module only: no rdsa import, so that it runs in whatever
Python Webots starts. The request is the JSON file named by RDSA_WEBOTS_REQUEST; the result is
written to the file the request names. The robot under test has no controller: this supervisor
reads it and moves its joints.

1. inventory: each Solid, joint and frame of the request by its DEF in the PROTO, with what
   Webots holds for the joints (axis, anchor, motor limits) and the Physics of each Solid;
2. kinematics, gravity off: for each joint vector, every joint is set to its value with
   Node.setJointPosition and the world pose of every Solid and frame is read;
3. rays, at zero: the probe's distance sensor is moved to each requested ray and its distance
   read, so that the collision geometry Webots uses is measured, not read back;
4. simulation, gravity on: the robot hangs for the requested steps; the root and every Solid
   are read before and after.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
import traceback

START = time.monotonic()


def main() -> None:
    from controller import Supervisor  # Webots' own module

    request = json.load(open(os.environ["RDSA_WEBOTS_REQUEST"], encoding="utf-8"))
    out: dict = {"inventory": {}, "kinematics": {"rows": []}, "rays": [], "simulation": None,
                 "seconds": {}}
    robot = Supervisor()
    out["seconds"]["start"] = round(time.monotonic() - START, 3)
    step = int(robot.getBasicTimeStep())
    try:
        run(robot, step, request, out)
    except Exception:  # the result says what broke; the verifier turns it into a diagnostic
        out["error"] = traceback.format_exc()
    with open(request["out"], "w", encoding="utf-8") as file:
        json.dump(out, file)
    sys.stdout.flush()
    robot.simulationQuit(0)


def _pose(node) -> list[float] | None:
    m = node.getPose()
    if m is None or len(m) != 16:
        return None
    return [m[3], m[7], m[11], m[0], m[1], m[2], m[4], m[5], m[6], m[8], m[9], m[10]]


def _field(node, name):
    field = node.getField(name)
    if field is None:
        return None
    kind = field.getTypeName()
    if kind == "SFFloat":
        return field.getSFFloat()
    if kind == "SFVec3f":
        return list(field.getSFVec3f())
    if kind == "SFString":
        return field.getSFString()
    if kind == "SFNode":
        return field.getSFNode()
    if kind == "MFNode":
        return [field.getMFNode(i) for i in range(field.getCount())]
    if kind == "MFVec3f":
        return [list(field.getMFVec3f(i)) for i in range(field.getCount())]
    return None


def run(robot, step: int, request: dict, out: dict) -> None:
    under = robot.getFromDef(request["robot"])
    if under is None:
        out["error"] = f"the robot {request['robot']} is not in the world"
        return
    world_info = robot.getFromDef("RDSA_WORLD_INFO")

    clock = time.monotonic()
    proto = robot.getFromDef(request["proto"])
    out["inventory"]["proto"] = None if proto is None else {
        "type": proto.getTypeName(), "base": proto.getBaseTypeName(), "pose": _pose(proto)}

    def node(define: str):
        if define == request.get("robot_def"):
            return under
        return robot.getFromDef(define)

    solids = {name: node(d) for name, d in request["links"].items()}
    joints = {name: node(d) for name, d in request["joints"].items()}
    frames = {name: node(d) for name, d in request["frames"].items()}
    out["seconds"]["nodes"] = round(time.monotonic() - clock, 3)
    inventory = out["inventory"]
    inventory["links"] = {}
    for name, found in solids.items():
        if found is None:
            inventory["links"][name] = None
            continue
        physics = _field(found, "physics") if found.getTypeName() != "Robot" else None
        entry = {"type": found.getTypeName(), "name": _field(found, "name")}
        if physics is not None:
            entry["physics"] = {"mass": _field(physics, "mass"),
                                "center_of_mass": _field(physics, "centerOfMass"),
                                "inertia": _field(physics, "inertiaMatrix")}
        inventory["links"][name] = entry
    inventory["joints"] = {}
    for name, found in joints.items():
        if found is None:
            inventory["joints"][name] = None
            continue
        parameters = _field(found, "jointParameters")
        devices = _field(found, "device") or []
        motors = [d for d in devices if d.getTypeName() in ("RotationalMotor", "LinearMotor")]
        motor = motors[0] if motors else None
        end = _field(found, "endPoint")
        inventory["joints"][name] = {
            "type": found.getTypeName(),
            "axis": _field(parameters, "axis") if parameters else None,
            "anchor": _field(parameters, "anchor") if parameters else None,
            "motor": None if motor is None else {
                "type": motor.getTypeName(), "name": _field(motor, "name"),
                "min": _field(motor, "minPosition"), "max": _field(motor, "maxPosition"),
                "velocity": _field(motor, "maxVelocity")},
            "sensors": [_field(d, "name") for d in devices
                        if d.getTypeName() == "PositionSensor"],
            "child": _field(end, "name") if end is not None else None}
    inventory["frames"] = {name: (found is not None) for name, found in frames.items()}
    clock = time.monotonic()
    out["seconds"]["inventory"] = round(clock - START, 3)  # since the controller started

    gravity = world_info.getField("gravity") if world_info is not None else None
    if gravity is not None:
        gravity.setSFFloat(0.0)
    robot.step(step)

    def set_joints(values: dict) -> dict:
        commanded = {}
        for name, found in joints.items():
            if found is None:
                continue
            value = float(values.get(name, 0.0))
            found.setJointPosition(value)
            commanded[name] = value
        return commanded

    def read() -> dict:
        found = {name: (_pose(n) if n is not None else None) for name, n in solids.items()}
        found |= {name: (_pose(n) if n is not None else None) for name, n in frames.items()}
        return found

    for vector in request["vectors"]:
        commanded = set_joints(vector["values"])
        robot.step(step)
        out["kinematics"]["rows"].append({"label": vector["label"], "commanded": commanded,
                                          "poses": read()})
    set_joints({})
    robot.step(step)
    out["seconds"]["kinematics"] = round(time.monotonic() - clock, 3)
    clock = time.monotonic()

    me = robot.getSelf()
    sensor = robot.getDevice("rdsa_ray")
    if sensor is not None and request.get("rays"):
        sensor.enable(step)
        translation, rotation = me.getField("translation"), me.getField("rotation")
        for ray in request["rays"]:
            origin, direction = ray["origin"], ray["direction"]
            # Turn +x onto the direction: about x cross d, by the angle between them.
            axis = [0.0, -direction[2], direction[1]]
            norm = math.sqrt(sum(v * v for v in axis))
            angle = math.acos(max(-1.0, min(1.0, direction[0])))
            if norm < 1e-12:
                axis, angle = [0.0, 0.0, 1.0], (0.0 if direction[0] > 0 else math.pi)
            else:
                axis = [v / norm for v in axis]
            translation.setSFVec3f(list(origin))
            rotation.setSFRotation(axis + [angle])
            robot.step(step)
            robot.step(step)
            out["rays"].append({**ray, "distance": sensor.getValue()})
        sensor.disable()
    out["seconds"]["rays"] = round(time.monotonic() - clock, 3)
    clock = time.monotonic()

    steps = int(request.get("settle_steps", 0))
    if steps and gravity is not None:
        gravity.setSFFloat(9.81)
        start = read()
        for _ in range(steps):
            if robot.step(step) == -1:
                break
        end = read()
        out["simulation"] = {"steps": steps, "step_s": step / 1000.0, "start": start,
                             "end": end, "finite": all(
                                 v is not None and all(math.isfinite(x) for x in v)
                                 for v in end.values())}
    out["seconds"]["simulation"] = round(time.monotonic() - clock, 3)


if __name__ == "__main__":
    main()
