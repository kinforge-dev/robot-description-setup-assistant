"""Pictures of an exported arm in Isaac Sim, for the PRs of #256 and #259 (test branch only).

    <isaac python> tools/isaac_render.py <artifact folder> <out folder> [motion.json]

Runs in Isaac Sim's own Python, after the checks. Opens <artifact>/**/*.isaac.usda headless with
RTX rendering, adds a camera, lights, a grey floor and, because the test arm has no visual
meshes, a stick figure of it (a sphere at each link, a rod from each link to its children, taken
from the URDF copy in reference/), all in memory: the files are not changed. Writes:
- pose_<i>.png: the arm at each waypoint;
- sweep/frame_<n>.png: the arm moving through the waypoints, at 30 frames a second, for the
  caller to turn into an MP4 with ffmpeg.
The waypoints come from motion.json ({"waypoints": [{"name", "seconds", "joints"}]}), such as
the collision-free motion MoveIt planned in tools/motions/. Without one, they are the check poses
of reference_poses.json, which are chosen to expose wrong axes and frames, NOT to avoid
collisions: the arm may pass through its own base. Either way this is a kinematic replay: joint
angles are set on each frame with gravity off, nothing is simulated or collision-checked.
Mimic followers are set from names.json (multiplier * leader + offset).
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path


def main(artifact: str, out: str, motion: str | None = None) -> int:
    folder, target = Path(artifact), Path(out)
    stage_file = next(folder.rglob("*.isaac.usda"))
    record = json.loads(next(folder.rglob("isaac.json")).read_text(encoding="utf-8"))
    names = json.loads(next(folder.rglob("names.json")).read_text(encoding="utf-8"))
    mimics = {joint: spec["mimic"] for joint, spec in names["joints"].items()
              if spec.get("mimic")}
    if motion:
        waypoints = json.loads(Path(motion).read_text(encoding="utf-8"))["waypoints"]
    else:
        cases = json.loads(next(folder.rglob("reference_poses.json")).read_text(
            encoding="utf-8"))["cases"]
        waypoints = [{"name": f"check pose {i}", "seconds": 1.3, "joints": c["joints"]}
                     for i, c in enumerate(cases)]
    target.mkdir(parents=True, exist_ok=True)
    (target / "sweep").mkdir(exist_ok=True)

    from isaacsim import SimulationApp  # type: ignore[import-not-found]

    app = SimulationApp({"headless": True, "width": 1280, "height": 720})
    try:
        import numpy as np  # type: ignore[import-not-found]
        import omni.replicator.core as rep  # type: ignore[import-not-found]
        import omni.usd  # type: ignore[import-not-found]
        from isaacsim.core.api import World  # type: ignore[import-not-found]
        from isaacsim.core.prims import Articulation  # type: ignore[import-not-found]
        from PIL import Image  # type: ignore[import-not-found]
        from pxr import Gf, UsdGeom, UsdLux  # type: ignore[import-not-found]

        context = omni.usd.get_context()
        context.open_stage(str(stage_file))
        while context.get_stage_loading_status()[2] > 0:
            app.update()
        stage = context.get_stage()
        has_meshes = any(prim.IsA(UsdGeom.Mesh) for prim in stage.Traverse())
        if not has_meshes:  # the test arm: links with masses and no visual geometry
            add_figure(stage, folder, record["links"], Gf, UsdGeom)
        bounds = UsdGeom.BBoxCache(0, ["default", "render"]).ComputeWorldBound(
            stage.GetDefaultPrim()).ComputeAlignedRange()
        low, high = bounds.GetMin(), bounds.GetMax()
        if bounds.IsEmpty():
            low, high = Gf.Vec3d(-0.5, -0.5, 0.0), Gf.Vec3d(0.5, 0.5, 1.2)
        centre = (low + high) / 2
        size = max((high - low)[0], (high - low)[1], (high - low)[2], 0.3)
        light = UsdLux.DomeLight.Define(stage, "/RdsaRender/Dome")
        light.CreateIntensityAttr(1000.0)
        sun = UsdLux.DistantLight.Define(stage, "/RdsaRender/Sun")
        sun.CreateIntensityAttr(2500.0)
        UsdGeom.Xformable(sun).AddRotateXYZOp().Set(Gf.Vec3f(-45.0, 0.0, 30.0))
        floor = UsdGeom.Cube.Define(stage, "/RdsaRender/Floor")
        floor.CreateDisplayColorAttr([Gf.Vec3f(0.55, 0.55, 0.58)])
        xf = UsdGeom.Xformable(floor)
        xf.AddTranslateOp().Set(Gf.Vec3d(centre[0], centre[1], min(low[2], 0.0) - 0.011))
        xf.AddScaleOp().Set(Gf.Vec3f(size * 1.5, size * 1.5, 0.01))

        world = World(stage_units_in_meters=1.0, physics_dt=1 / 60, rendering_dt=1 / 60)
        art = Articulation(prim_paths_expr=record["articulation_root"], name="rdsa_render")
        world.scene.add(art)
        world.reset()
        world.get_physics_context().set_gravity(0.0)
        dofs = list(art.dof_names)

        # The arm reaches about its own size around the default pose: aim a little above the
        # middle and stand back far enough that it stays in view when it lifts.
        aim = centre + Gf.Vec3d(0.0, 0.0, 0.2 * size)
        eye = aim + Gf.Vec3d(1.0, -1.0, 0.5) * size * 2.0
        camera = rep.create.camera(position=tuple(eye), look_at=tuple(aim))
        product = rep.create.render_product(camera, (1280, 720))
        rgb = rep.AnnotatorRegistry.get_annotator("rgb")
        rgb.attach([product])

        def pose(values: dict) -> None:
            q = np.zeros((1, len(dofs)), dtype=np.float32)
            values = dict(values)
            for follower, spec in mimics.items():
                values[follower] = spec.get("multiplier", 1.0) * values.get(
                    spec["joint"], 0.0) + spec.get("offset", 0.0)
            for name, value in values.items():
                if name in dofs:
                    q[0, dofs.index(name)] = value
            art.set_joint_positions(q)
            art.set_joint_velocities(np.zeros_like(q))
            art.set_joint_position_targets(q)

        def shot(path: Path, warmup: int = 1) -> None:
            for _ in range(warmup):
                world.step(render=True)
            rep.orchestrator.step(rt_subframes=4, pause_timeline=False)
            data = np.asarray(rgb.get_data())
            Image.fromarray(data[..., :3].astype(np.uint8)).save(path)

        for i, point in enumerate(waypoints):
            pose(point["joints"])
            shot(target / f"pose_{i}.png", warmup=30 if i == 0 else 5)

        # Hold the first waypoint for its seconds, then ease into each next one over its own.
        frames = []
        first = waypoints[0]["joints"]
        frames += [first] * int(waypoints[0].get("seconds", 1.0) * 30)
        for a, b in zip(waypoints, waypoints[1:], strict=False):
            steps = max(2, int(b.get("seconds", 1.0) * 30))
            for n in range(1, steps + 1):
                s = 0.5 - 0.5 * math.cos(math.pi * n / steps)  # ease in and out
                ja, jb = a["joints"], b["joints"]
                frames.append({k: ja.get(k, 0.0) + s * (jb.get(k, 0.0) - ja.get(k, 0.0))
                               for k in set(ja) | set(jb)})
        frames += [waypoints[-1]["joints"]] * 15
        for n, values in enumerate(frames):
            pose(values)
            shot(target / "sweep" / f"frame_{n:04d}.png")
        (target / "render.json").write_text(json.dumps(
            {"stage": str(stage_file), "dof_names": dofs, "meshes": has_meshes,
             "bounds": [list(low), list(high)], "motion": motion or "reference_poses.json",
             "waypoints": [w["name"] for w in waypoints], "frames": len(frames), "fps": 30,
             "note": "kinematic replay, gravity off, no collision checking"},
            indent=1), encoding="utf-8")
    finally:
        app.close()
    return 0


def add_figure(stage, folder: Path, links: dict, Gf, UsdGeom) -> None:
    """Visual-only spheres and rods under each link prim (no collision, no mass)."""
    import xml.etree.ElementTree as ET

    urdf = ET.parse(next(folder.rglob("reference/*.urdf"))).getroot()
    prims = {name: (value["prim"] if isinstance(value, dict) else value)
             for name, value in links.items()}
    colour = [Gf.Vec3f(0.95, 0.45, 0.1)]
    for name, prim in prims.items():
        ball = UsdGeom.Sphere.Define(stage, f"{prim}/rdsa_figure_ball")
        ball.CreateRadiusAttr(0.045 if "finger" not in name else 0.015)
        ball.CreateDisplayColorAttr(colour)
    for joint in urdf.findall("joint"):
        parent = joint.find("parent").get("link")
        origin = joint.find("origin")
        xyz = [float(v) for v in (origin.get("xyz", "0 0 0") if origin is not None
                                  else "0 0 0").split()]
        vector = Gf.Vec3d(*xyz)
        length = vector.GetLength()
        if parent not in prims or length < 1e-6:
            continue
        rod = UsdGeom.Cylinder.Define(stage, f"{prims[parent]}/rdsa_figure_{joint.get('name')}")
        rod.CreateHeightAttr(length)
        rod.CreateRadiusAttr(0.025 if length > 0.1 else 0.008)
        rod.CreateAxisAttr("Z")
        rod.CreateDisplayColorAttr([Gf.Vec3f(0.2, 0.35, 0.8)])
        rotation = Gf.Rotation(Gf.Vec3d(0, 0, 1), vector / length)
        xf = UsdGeom.Xformable(rod)
        xf.AddTranslateOp().Set(vector / 2)
        xf.AddOrientOp(UsdGeom.XformOp.PrecisionDouble).Set(rotation.GetQuat())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
