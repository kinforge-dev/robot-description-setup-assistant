"""Load a portable URDF in PyBullet, headless, and report what PyBullet made of it (#260).
Runs in the Python that has PyBullet (pybullet 3.2.7 has wheels up to Python 3.11) and imports
nothing of rdsa:

    python3 pybullet_runner.py REQUEST.json RESULT.json

REQUEST: {"urdf": "<relocated URDF>", "fixed_base": bool, "flags": [names of pybullet.URDF_*],
"vectors": [{"label", "values": {joint: q}}], "mimic": {joint: {"joint", "multiplier",
"offset"}}, "steps": N, "drive": joint|null}.

One DIRECT connection, always disconnected at the end. Joint indices are found by name, never
assumed. For each vector every joint is reset (mimic joints from the URDF's own <mimic>, which
PyBullet does not read) and the world pose of every link frame is read: the base from
getBasePositionAndOrientation, which gives its centre of mass, turned back to the link frame by
its local inertial frame; every other link from getLinkState's URDF link frame. Then a bounded
run with gravity: the first joint driven by a velocity motor, the base and the state recorded.

Poses are x y z, then the quaternion x y z w, in the world.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

STEP_S = 1.0 / 240.0


def _pose(position, orientation) -> list[float]:
    return [float(v) for v in position] + [float(v) for v in orientation]


def main() -> int:
    request = json.loads(Path(sys.argv[1]).read_text())
    result: dict = {}
    import pybullet as p

    result["versions"] = {"pybullet": _version(), "api": p.getAPIVersion(),
                          "python": sys.version.split()[0]}
    client = p.connect(p.DIRECT)
    try:
        flags = 0
        for name in request.get("flags", []):
            flags |= getattr(p, name)
        result["flags"] = {"names": request.get("flags", []), "value": flags,
                           "useFixedBase": bool(request["fixed_base"])}
        try:
            body = p.loadURDF(request["urdf"], useFixedBase=bool(request["fixed_base"]),
                              flags=flags, physicsClientId=client)
        except p.error as error:
            result["error"] = f"loadURDF: {error}"
            return _write(result)
        base_name, root_name = (s.decode() for s in p.getBodyInfo(body, physicsClientId=client))
        joints: dict[str, dict] = {}
        links: dict[str, dict] = {}
        index: dict[str, int] = {}
        for i in range(p.getNumJoints(body, physicsClientId=client)):
            info = p.getJointInfo(body, i, physicsClientId=client)
            name, link = info[1].decode(), info[12].decode()
            kind = {p.JOINT_REVOLUTE: "revolute", p.JOINT_PRISMATIC: "prismatic",
                    p.JOINT_FIXED: "fixed", p.JOINT_SPHERICAL: "spherical",
                    p.JOINT_PLANAR: "planar"}.get(info[2], str(info[2]))
            joints[name] = {"index": i, "type": kind, "child": link,
                            "parent_index": info[16], "lower": info[8], "upper": info[9],
                            "effort": info[10], "velocity": info[11],
                            "axis": [float(v) for v in info[13]],
                            "damping": info[6], "friction": info[7]}
            index[name] = i
            links[link] = {"index": i}
        links[base_name] = {"index": -1}
        # getJointInfo gives the axis in the child's inertial frame; the URDF in its link frame.
        for entry in joints.values():
            orientation = p.getDynamicsInfo(body, entry["index"], physicsClientId=client)[4]
            turned = p.multiplyTransforms([0, 0, 0], orientation, entry["axis"], [0, 0, 0, 1])[0]
            entry["axis_in_inertial_frame"] = entry["axis"]
            entry["axis"] = [float(v) for v in turned]
        for entry in links.values():
            dynamics = p.getDynamicsInfo(body, entry["index"], physicsClientId=client)
            entry |= {"mass_kg": dynamics[0], "lateral_friction": dynamics[1],
                      "inertia_diagonal": [float(v) for v in dynamics[2]],
                      "inertial_pose": _pose(dynamics[3], dynamics[4]),
                      "restitution": dynamics[5], "rolling_friction": dynamics[6],
                      "spinning_friction": dynamics[7]}
            shapes = p.getCollisionShapeData(body, entry["index"], physicsClientId=client)
            entry["collision"] = [{"type": {p.GEOM_MESH: "mesh", p.GEOM_BOX: "box",
                                            p.GEOM_SPHERE: "sphere",
                                            p.GEOM_CYLINDER: "cylinder",
                                            p.GEOM_CAPSULE: "capsule"}.get(s[2], str(s[2])),
                                   "dimensions": [float(v) for v in s[3]],
                                   "file": s[4].decode(errors="replace") if s[4] else None}
                                  for s in shapes]
            aabb = p.getAABB(body, entry["index"], physicsClientId=client)
            entry["aabb"] = [list(aabb[0]), list(aabb[1])]
        result["inventory"] = {"base": base_name, "body": root_name, "joints": joints,
                               "links": links}
        moving = [n for n, j in joints.items() if j["type"] in ("revolute", "prismatic")]
        mimic = request.get("mimic", {})
        local = p.getDynamicsInfo(body, -1, physicsClientId=client)[3:5]
        inverse_local = p.invertTransform(local[0], local[1])

        def read() -> dict:
            out = {}
            com = p.getBasePositionAndOrientation(body, physicsClientId=client)
            position, orientation = p.multiplyTransforms(com[0], com[1], *inverse_local)
            out[base_name] = _pose(position, orientation)
            for name, entry in links.items():
                if entry["index"] < 0:
                    continue
                state = p.getLinkState(body, entry["index"], computeForwardKinematics=True,
                                       physicsClientId=client)
                out[name] = _pose(state[4], state[5])
            return out

        rows = []
        for vector in request["vectors"]:
            values = {n: float(vector["values"].get(n, 0.0)) for n in moving}
            for _ in range(len(mimic) + 1):
                for name, coupling in mimic.items():
                    values[name] = coupling["offset"] + coupling["multiplier"] * values.get(
                        coupling["joint"], 0.0)
            for name in moving:
                p.resetJointState(body, index[name], values.get(name, 0.0), 0.0,
                                  physicsClientId=client)
            held = {n: p.getJointState(body, index[n], physicsClientId=client)[0]
                    for n in moving}
            rows.append({"label": vector["label"], "values": vector["values"],
                         "commanded": values, "positions": held, "links": read()})
        result["kinematics"] = {"rows": rows}

        # A bounded state smoke test with gravity, from zero.
        for name in moving:
            p.resetJointState(body, index[name], 0.0, 0.0, physicsClientId=client)
        p.setGravity(0, 0, -9.81, physicsClientId=client)
        p.setTimeStep(STEP_S, physicsClientId=client)
        drive = request.get("drive")
        if drive in index:
            p.setJointMotorControl2(body, index[drive], p.VELOCITY_CONTROL, targetVelocity=0.5,
                                    force=max(1.0, joints[drive]["effort"] or 1.0),
                                    physicsClientId=client)
        start = read()
        start_q = {n: p.getJointState(body, index[n], physicsClientId=client)[0] for n in moving}
        finite = True
        steps = int(request.get("steps", 240))
        for _ in range(steps):
            p.stepSimulation(physicsClientId=client)
        end = read()
        end_q = {n: p.getJointState(body, index[n], physicsClientId=client)[0] for n in moving}
        for pose in end.values():
            finite &= all(math.isfinite(v) for v in pose)
        finite &= all(math.isfinite(v) for v in end_q.values())
        result["simulation"] = {"steps": steps, "step_s": STEP_S, "drive": drive,
                                "speed": 0.5, "start": {"links": start, "positions": start_q},
                                "end": {"links": end, "positions": end_q}, "finite": finite}
    except Exception as error:
        result["error"] = f"{type(error).__name__}: {error}"
    finally:
        p.disconnect(physicsClientId=client)
    return _write(result)


def _version() -> str | None:
    try:
        from importlib import metadata

        return metadata.version("pybullet")
    except Exception:
        return None


def _write(result: dict) -> int:
    Path(sys.argv[2]).write_text(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
