"""Runs inside the Python of Isaac Sim, never inside RDSA (#256). EXPERIMENTAL: loads on 6.2.0.

    <isaac python> isaac_runner.py request.json result.json

Reads the request that rdsa.verify.isaac wrote, opens the stage headless, waits for it to load,
starts physics and measures; writes what it measured to result.json. It judges nothing: RDSA
compares the result with the reference poses. Only the standard library and Isaac Sim are
imported, so that it runs in the Python that ships with Isaac Sim.

Phases, each recorded in the result:
1. load: the stage opens, every layer resolves, the articulation initialises; the DOF names.
2. kinematics: gravity off, each reference joint vector is set, the articulation is updated
   without stepping where the API allows it (else one step), and the world pose of each link is
   read from physics.
3. scenario: gravity on, start at zero, position drives hold their targets, ``steps`` steps;
   root drift, the largest joint speed, non-finite values, and each mimic follower against
   multiplier * source + offset with the source moved to its first reference value.

Isaac Sim API: written against isaacsim.core.api / isaacsim.core.prims of Isaac Sim 5 and 6.
Where 6.2 renamed something, the result records which import was used ("api").
"""
from __future__ import annotations

import json
import math
import sys
import time
import traceback


def _quat_xyzw(wxyz):
    w, x, y, z = (float(v) for v in wxyz)
    return [x, y, z, w]


def _finite(values) -> bool:
    return all(math.isfinite(float(v)) for v in values)


def main(request_path: str, result_path: str) -> int:
    request = json.loads(open(request_path, encoding="utf-8").read())
    result: dict = {"job_id": request["job_id"], "digest": request["digest"], "phases": {},
                    "api": {}, "started": time.time()}

    def save() -> None:
        result["ended"] = time.time()
        with open(result_path, "w", encoding="utf-8") as stream:
            json.dump(result, stream, indent=1)

    from isaacsim import SimulationApp  # type: ignore[import-not-found]

    app = SimulationApp({"headless": True})
    try:
        import omni.kit.app  # type: ignore[import-not-found]
        import omni.usd  # type: ignore[import-not-found]
        from pxr import Gf, UsdGeom, UsdPhysics  # type: ignore[import-not-found]

        result["versions"] = {
            "kit": omni.kit.app.get_app().get_build_version(),
            "isaac_sim": request.get("isaac_sim_version_found"),
        }
        from isaacsim.core.api import World  # type: ignore[import-not-found]
        try:
            from isaacsim.core.prims import Articulation  # type: ignore[import-not-found]
            result["api"]["articulation"] = "isaacsim.core.prims.Articulation"
        except ImportError:  # 6.x experimental API
            from isaacsim.core.experimental.prims import (  # type: ignore[import-not-found]
                Articulation,
            )
            result["api"]["articulation"] = "isaacsim.core.experimental.prims.Articulation"

        # 1. load
        context = omni.usd.get_context()
        if not context.open_stage(request["stage"]):
            result["phases"]["load"] = {"ok": False, "error": "open_stage refused the file"}
            return 0
        while omni.usd.get_context().get_stage_loading_status()[2] > 0:
            app.update()
        stage = context.get_stage()
        world = World(stage_units_in_meters=1.0, physics_dt=request.get("dt", 1 / 120),
                      rendering_dt=request.get("dt", 1 / 120))
        root = request["articulation_root"]
        art = Articulation(prim_paths_expr=root, name="rdsa_robot")
        world.scene.add(art)
        world.reset()
        dofs = list(art.dof_names)
        bodies = {link: prim for link, prim in request["links"].items()
                  if stage.GetPrimAtPath(prim).HasAPI(UsdPhysics.RigidBodyAPI)}
        result["phases"]["load"] = {
            "ok": True, "dof_names": dofs, "num_dof": len(dofs),
            "bodies": sorted(bodies), "body_names": list(getattr(art, "body_names", []) or []),
            "missing_prims": sorted(link for link, prim in request["links"].items()
                                    if not stage.GetPrimAtPath(prim).IsValid()),
        }
        save()

        cache = UsdGeom.XformCache()

        def nested_offsets():
            # A link merged into a body is a plain Xform under it: its pose in the body is static.
            found = {}
            for link, prim_path in request["links"].items():
                if link in bodies:
                    continue
                prim = stage.GetPrimAtPath(prim_path)
                parent = prim.GetParent()
                while parent and not parent.HasAPI(UsdPhysics.RigidBodyAPI):
                    parent = parent.GetParent()
                if not parent:
                    continue
                body_link = next((k for k, v in bodies.items() if v == str(parent.GetPath())),
                                 None)
                if body_link is None:
                    continue
                relative = cache.GetLocalToWorldTransform(prim) * \
                    cache.GetLocalToWorldTransform(parent).GetInverse()
                found[link] = (body_link, relative)
            return found

        offsets = nested_offsets()
        index = {name: i for i, name in enumerate(dofs)}
        from isaacsim.core.prims import RigidPrim  # type: ignore[import-not-found]

        body_links = sorted(bodies)
        rigid = RigidPrim(prim_paths_expr=[bodies[link] for link in body_links],
                          name="rdsa_bodies")
        world.scene.add(rigid)
        world.reset()

        def poses():
            positions, orientations = rigid.get_world_poses()
            found = {link: {"xyz": [float(v) for v in positions[i]],
                            "quat": _quat_xyzw(orientations[i])}
                     for i, link in enumerate(body_links)}
            for link, (body, relative) in offsets.items():
                pose = found[body]
                x, y, z, w = pose["quat"]
                body_tf = Gf.Matrix4d().SetTransform(Gf.Rotation(Gf.Quatd(w, x, y, z)),
                                                     Gf.Vec3d(*pose["xyz"]))
                world_tf = relative * body_tf
                q = world_tf.ExtractRotationQuat()
                found[link] = {"xyz": list(world_tf.ExtractTranslation()),
                               "quat": [*q.GetImaginary(), q.GetReal()]}
            return found

        def vector(values):
            import numpy as np  # type: ignore[import-not-found]

            q = np.zeros((1, len(dofs)), dtype=np.float32)
            for name, value in values.items():
                if name in index:
                    q[0, index[name]] = value
            return q

        def settle():
            view = getattr(world, "physics_sim_view", None)
            if view is not None and hasattr(view, "update_articulations_kinematic"):
                view.update_articulations_kinematic()
                result["api"]["kinematic_update"] = "update_articulations_kinematic"
            else:
                world.step(render=False)
                result["api"]["kinematic_update"] = "one step"

        # 2. kinematics, gravity off
        scene = world.get_physics_context()
        gravity = scene.get_gravity()
        scene.set_gravity(0.0)
        cases = []
        for case in request["cases"]:
            values = dict(case["joints"])
            for follower, mimic in request["mimics"].items():
                values[follower] = values.get(mimic["joint"], 0.0) * mimic["multiplier"] + \
                    mimic["offset"]
            art.set_joint_positions(vector(values))
            art.set_joint_velocities(vector({}))
            settle()
            read = poses()
            cases.append({"joints": values, "poses": read,
                          "finite": all(_finite(p["xyz"]) and _finite(p["quat"])
                                        for p in read.values())})
        result["phases"]["kinematics"] = {"ok": True, "cases": cases}
        save()

        # 3. scenario, gravity on
        # get_gravity gives (direction, magnitude >= 0); set_gravity takes a signed value along
        # the up axis, so a magnitude passed back as it is would point gravity up.
        magnitude = abs(float(gravity[1])) if isinstance(gravity, tuple) and gravity[1] else 9.81
        scene.set_gravity(-magnitude)
        world.reset()
        art.set_joint_positions(vector({}))
        targets = vector({})
        for name, drive in request["drives"].items():
            if drive["mode"] == "position" and name in index:
                targets[0, index[name]] = 0.0
        art.set_joint_position_targets(targets)
        start = poses()
        root_link = request["root_link"]
        speeds, finite = 0.0, True
        for _ in range(int(request["steps"])):
            world.step(render=False)
            velocities = art.get_joint_velocities()[0]
            finite = finite and _finite(velocities)
            speeds = max(speeds, max((abs(float(v)) for v in velocities), default=0.0))
        end = poses()
        drift = math.dist(start[root_link]["xyz"], end[root_link]["xyz"]) \
            if root_link in start and root_link in end else None
        measured_mimics = {}
        if request["mimics"]:
            source_values = request["cases"][1]["joints"] if len(request["cases"]) > 1 else {}
            targets = vector({k: v for k, v in source_values.items()
                              if request["drives"].get(k, {}).get("mode") == "position"})
            art.set_joint_position_targets(targets)
            art.set_joint_positions(vector(source_values))
            for _ in range(int(request["steps"])):
                world.step(render=False)
            positions = art.get_joint_positions()[0]
            for follower, mimic in request["mimics"].items():
                if follower in index and mimic["joint"] in index:
                    measured_mimics[follower] = {
                        "source": float(positions[index[mimic["joint"]]]),
                        "follower": float(positions[index[follower]])}
        result["phases"]["scenario"] = {
            "ok": True, "steps": int(request["steps"]), "dt": request.get("dt", 1 / 120),
            "root_drift_m": drift, "max_joint_speed": speeds, "finite": finite,
            "start_root": start.get(root_link), "end_root": end.get(root_link),
            "mimics": measured_mimics,
        }
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        save()
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
