"""Runs inside the Python of Isaac Sim with Isaac Lab, never inside RDSA (#259). NOT YET RUN.

    <isaac python> isaac_lab_runner.py request.json result.json

Builds a headless scene with two clones of ROBOT_CFG from the delivered configuration module,
resets it twice (deterministic initialisation), gives a bounded joint target to clone 1 only,
steps, and writes the joint states. RDSA judges isolation and finite state.

Written against the source of Isaac Lab v3.0.0 (the tag NVIDIA pairs with Isaac Sim 6.2):
data are ProxyArray, read with ``.torch``; joint state is written with
``write_joint_position_to_sim_index`` / ``write_joint_velocity_to_sim_index``; targets with
``set_joint_position_target_index`` (deprecated in 3.0 for the actuator command API, still there);
clone prim paths from ``root_view.prim_paths``. Not yet run.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import traceback


def main(request_path: str, result_path: str) -> int:
    request = json.loads(open(request_path, encoding="utf-8").read())
    result: dict = {"job_id": request["job_id"], "digest": request["digest"],
                    "input": request["input"], "steps": request["steps"]}
    from isaaclab.app import AppLauncher  # type: ignore[import-not-found]

    app = AppLauncher(headless=True).app
    try:
        import importlib.metadata as metadata

        import isaaclab.sim as sim_utils  # type: ignore[import-not-found]
        import torch  # type: ignore[import-not-found]
        from isaaclab.scene import (  # type: ignore[import-not-found]
            InteractiveScene,
            InteractiveSceneCfg,
        )
        from isaaclab.utils import configclass  # type: ignore[import-not-found]

        result["versions"] = {"isaac_lab": metadata.version("isaaclab"),
                              "isaac_sim": metadata.version("isaacsim")
                              if _has("isaacsim") else None}
        spec = importlib.util.spec_from_file_location("rdsa_robot_cfg", request["module"])
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(module)  # type: ignore[union-attr]  # checks the digest

        @configclass
        class SceneCfg(InteractiveSceneCfg):
            robot = module.ROBOT_CFG

        sim = sim_utils.SimulationContext(sim_utils.SimulationCfg(dt=1 / 120, device="cuda:0"))
        scene = InteractiveScene(SceneCfg(num_envs=request["num_envs"], env_spacing=3.0))
        sim.reset()
        robot = scene["robot"]
        view = getattr(robot, "root_view", None)
        result["prim_paths"] = [str(p) for p in getattr(view, "prim_paths", [])][:2]
        result["joint_names"] = list(robot.joint_names)

        def tensor(value):
            return value.torch if hasattr(value, "torch") else value  # ProxyArray in 3.0

        def write(position, velocity):
            robot.write_joint_position_to_sim_index(position=position)
            robot.write_joint_velocity_to_sim_index(velocity=velocity)

        resets = []
        try:
            for _ in range(2):
                scene.reset()
                write(tensor(robot.data.default_joint_pos), tensor(robot.data.default_joint_vel))
                scene.write_data_to_sim()
                sim.step(render=False)
                scene.update(sim.get_physics_dt())
                resets.append(tensor(robot.data.joint_pos).cpu().tolist())
            result["reset_ok"] = True
        except Exception:
            result["reset_ok"] = False
            result["reset_error"] = traceback.format_exc()
        result["resets"] = resets
        targets = tensor(robot.data.default_joint_pos).clone()
        for name, value in request["input"].items():
            if name in result["joint_names"]:
                targets[1, result["joint_names"].index(name)] = value
        for _ in range(int(request["steps"])):
            robot.set_joint_position_target_index(target=targets, full_data=True)
            scene.write_data_to_sim()
            sim.step(render=False)
            scene.update(sim.get_physics_dt())
        after = tensor(robot.data.joint_pos)
        result["after"] = after.cpu().tolist()
        result["finite"] = bool(torch.isfinite(after).all())
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        with open(result_path, "w", encoding="utf-8") as stream:
            json.dump(result, stream, indent=1)
        app.close()
    return 0


def _has(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
