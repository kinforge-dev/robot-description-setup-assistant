#!/usr/bin/env python3
# mypy: ignore-errors
# (A program for the Python of ROS: rclpy and moveit_msgs are not typed, and rdsa is not imported.)
"""Build a MoveIt configuration with its description in a fresh workspace, start move_group and
plan with it (#257). Planning only: nothing is executed, no controller is started.

    python3 rdsa/rdsa/verify/moveit_check.py EXPORT WORKSPACE CASES OUT

EXPORT is the folder of a moveit_config export: the description package and the
<robot>_moveit_config package beside it. WORKSPACE must not exist. CASES is JSON:

    {"prefixes": ["", "left_"],
     "tcp_link": "...", "flange_link": "...", "root": "world",
     "tolerance": {"position_m": 1e-6, "angle_rad": 1e-6,
                   "goal_position_m": 0.001, "goal_angle_rad": 0.01},
     "fk": [{"label": ..., "joints": {name: value}, "expected": {link: {"xyz": [...],
             "quat": [x, y, z, w]}}, "expect_mismatch": false}],
     "plan": {"start": {joint: value}, "goal": {"joints": {...}, "tcp": {"xyz", "quat"}},
              "scene": [{"id", "size": [x, y, z], "xyz": [...]}]},
     "unreachable": {"xyz": [...], "quat": [...]},
     "attempts": 3}

Joint and link names in CASES have no prefix; each run puts its prefix before them. Needs a
sourced ROS 2 Jazzy with colcon, xacro and MoveIt (move_group, moveit_kinematics,
moveit_planners_ompl, moveit_configs_utils). Writes OUT: each step with status pass, fail or
not_run, what it compared, the plans, and the versions of what ran.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

NEEDED = ("moveit_ros_move_group", "moveit_kinematics", "moveit_planners_ompl",
          "moveit_configs_utils", "moveit_simple_controller_manager", "xacro")
SERVICES = ("/compute_fk", "/compute_ik", "/plan_kinematic_path", "/check_state_validity",
            "/apply_planning_scene")
WAIT_S = 90
LOG_TAIL = 4000
# What move_group prints when a plugin of the configuration is not there.
PLUGIN_ERRORS = ("failed to load", "could not find library", "unable to load plugin",
                 "no kinematics plugins defined", "exception while loading planner",
                 "could not be instantiated", "does not exist. declared types")


def step(id_, status, summary="", **more):
    return {"id": id_, "status": status, "summary": summary, **more}


def package_version(name):
    try:
        from ament_index_python.packages import get_package_share_directory

        return ET.parse(Path(get_package_share_directory(name), "package.xml")).findtext(
            "version")
    except Exception:
        return None


def versions():
    found = [{"name": "ros2", "version": os.environ.get("ROS_DISTRO")}]
    found += [{"name": name, "version": package_version(name)} for name in NEEDED]
    return found


# Poses: xyz and quaternion x y z w ------------------------------------------------------------

def angle_between(a, b):
    dot = abs(sum(x * y for x, y in zip(a, b, strict=False)))
    return 2 * math.acos(min(1.0, dot))


def distance(a, b):
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b, strict=False)))


# ROS ---------------------------------------------------------------------------------------

class Client:
    def __init__(self, node):
        from moveit_msgs.srv import (
            ApplyPlanningScene,
            GetMotionPlan,
            GetPositionFK,
            GetPositionIK,
            GetStateValidity,
        )

        self.node = node
        self.kinds = {"/compute_fk": GetPositionFK, "/compute_ik": GetPositionIK,
                      "/plan_kinematic_path": GetMotionPlan,
                      "/check_state_validity": GetStateValidity,
                      "/apply_planning_scene": ApplyPlanningScene}
        self.clients = {name: node.create_client(kind, name) for name, kind in self.kinds.items()}

    def ready(self, deadline):
        import rclpy

        while time.monotonic() < deadline:
            if all(c.service_is_ready() for c in self.clients.values()):
                return []
            rclpy.spin_once(self.node, timeout_sec=0.2)
        return [name for name, c in self.clients.items() if not c.service_is_ready()]

    def call(self, name, request, timeout=60.0):
        import rclpy

        future = self.clients[name].call_async(request)
        rclpy.spin_until_future_complete(self.node, future, timeout_sec=timeout)
        if not future.done():
            raise TimeoutError(f"{name} did not answer within {timeout} s")
        return future.result()


def robot_state(values, prefix):
    from moveit_msgs.msg import RobotState
    from sensor_msgs.msg import JointState

    state = RobotState()
    state.joint_state = JointState(name=[prefix + n for n in values],
                                   position=[float(v) for v in values.values()])
    state.is_diff = False
    return state


def fk(client, values, links, prefix, root):
    from moveit_msgs.srv import GetPositionFK

    request = GetPositionFK.Request()
    request.header.frame_id = root
    request.fk_link_names = [prefix + link for link in links]
    request.robot_state = robot_state(values, prefix)
    answer = client.call("/compute_fk", request)
    if answer.error_code.val != 1:
        return None, answer.error_code.val
    poses = {}
    for name, stamped in zip(answer.fk_link_names, answer.pose_stamped, strict=False):
        p, q = stamped.pose.position, stamped.pose.orientation
        poses[name[len(prefix):]] = {"xyz": [p.x, p.y, p.z], "quat": [q.x, q.y, q.z, q.w]}
    return poses, 1


def valid(client, values, prefix):
    from moveit_msgs.srv import GetStateValidity

    request = GetStateValidity.Request()
    request.robot_state = robot_state(values, prefix)
    request.group_name = "arm"
    answer = client.call("/check_state_validity", request)
    contacts = sorted({tuple(sorted((c.contact_body_1, c.contact_body_2)))
                       for c in answer.contacts})
    return bool(answer.valid), [list(c) for c in contacts]


def scene(client, boxes, root, remove=False):
    from geometry_msgs.msg import Pose
    from moveit_msgs.msg import CollisionObject, PlanningScene
    from moveit_msgs.srv import ApplyPlanningScene
    from shape_msgs.msg import SolidPrimitive

    message = PlanningScene(is_diff=True)
    for box in boxes:
        item = CollisionObject()
        item.id = box["id"]
        item.header.frame_id = root
        if remove:
            item.operation = CollisionObject.REMOVE
        else:
            item.primitives = [SolidPrimitive(type=SolidPrimitive.BOX,
                                              dimensions=[float(v) for v in box["size"]])]
            pose = Pose()
            pose.position.x, pose.position.y, pose.position.z = map(float, box["xyz"])
            pose.orientation.w = 1.0
            item.primitive_poses = [pose]
            item.operation = CollisionObject.ADD
        message.world.collision_objects.append(item)
    request = ApplyPlanningScene.Request(scene=message)
    return bool(client.call("/apply_planning_scene", request).success)


def plan(client, start, goal, prefix, cases, attempts):
    """Plan from start to goal: {"joints": {...}} or {"tcp": pose}. Returns the outcome."""
    from geometry_msgs.msg import Pose
    from moveit_msgs.msg import (
        BoundingVolume,
        Constraints,
        JointConstraint,
        OrientationConstraint,
        PositionConstraint,
    )
    from moveit_msgs.srv import GetMotionPlan
    from shape_msgs.msg import SolidPrimitive

    tolerance = cases["tolerance"]
    request = GetMotionPlan.Request()
    motion = request.motion_plan_request
    motion.group_name = "arm"
    motion.pipeline_id = "ompl"
    motion.planner_id = "RRTConnectkConfigDefault"
    motion.allowed_planning_time = 5.0
    motion.num_planning_attempts = 1
    motion.max_velocity_scaling_factor = 0.1
    motion.max_acceleration_scaling_factor = 0.1
    motion.start_state = robot_state(start, prefix)
    constraints = Constraints()
    if "joints" in goal:
        for name, value in goal["joints"].items():
            constraints.joint_constraints.append(JointConstraint(
                joint_name=prefix + name, position=float(value), tolerance_above=1e-3,
                tolerance_below=1e-3, weight=1.0))
    else:
        link = prefix + cases["tcp_link"]
        target = goal["tcp"]
        region = BoundingVolume()
        region.primitives = [SolidPrimitive(type=SolidPrimitive.SPHERE,
                                            dimensions=[tolerance["goal_position_m"]])]
        centre = Pose()
        centre.position.x, centre.position.y, centre.position.z = map(float, target["xyz"])
        centre.orientation.w = 1.0
        region.primitive_poses = [centre]
        position = PositionConstraint(link_name=link, constraint_region=region, weight=1.0)
        position.header.frame_id = cases["root"]
        orientation = OrientationConstraint(
            link_name=link, absolute_x_axis_tolerance=tolerance["goal_angle_rad"],
            absolute_y_axis_tolerance=tolerance["goal_angle_rad"],
            absolute_z_axis_tolerance=tolerance["goal_angle_rad"], weight=1.0)
        orientation.header.frame_id = cases["root"]
        x, y, z, w = map(float, target["quat"])
        orientation.orientation.x, orientation.orientation.y = x, y
        orientation.orientation.z, orientation.orientation.w = z, w
        constraints.position_constraints = [position]
        constraints.orientation_constraints = [orientation]
    motion.goal_constraints = [constraints]
    tries = []
    for _ in range(attempts):
        started = time.monotonic()
        answer = client.call("/plan_kinematic_path", request, timeout=60.0)
        response = answer.motion_plan_response
        code = response.error_code.val
        tries.append({"error_code": code, "seconds": round(time.monotonic() - started, 3)})
        if code == 1:
            points = response.trajectory.joint_trajectory.points
            names = [n[len(prefix):] for n in response.trajectory.joint_trajectory.joint_names]
            waypoints = [dict(zip(names, p.positions, strict=False)) for p in points]
            last = points[-1].time_from_start if points else None
            return {"success": True, "tries": tries, "names": names, "waypoints": waypoints,
                    "duration_s": last.sec + last.nanosec * 1e-9 if last else None}
    return {"success": False, "tries": tries}


def judge_plan(client, outcome, start, goal, prefix, cases):
    """The final pose error and the validity of every waypoint, in the scene as it is."""
    tolerance = cases["tolerance"]
    full = dict(start)
    checked, invalid = 0, []
    for waypoint in outcome["waypoints"]:
        state = {**full, **waypoint}
        ok, contacts = valid(client, state, prefix)
        checked += 1
        if not ok:
            invalid.append({"index": checked - 1, "contacts": contacts})
    final = {**full, **outcome["waypoints"][-1]}
    poses, _code = fk(client, final, [cases["tcp_link"]], prefix, cases["root"])
    found = {"waypoints_checked": checked, "invalid_waypoints": invalid,
             "final_joints": final}
    if poses is None:
        return {**found, "status": "fail", "summary": "compute_fk failed on the final state"}
    tcp = poses[cases["tcp_link"]]
    if "tcp" in goal:
        error_m = distance(tcp["xyz"], goal["tcp"]["xyz"])
        error_rad = angle_between(tcp["quat"], goal["tcp"]["quat"])
        within = error_m <= tolerance["goal_position_m"] * 1.0001 and \
            error_rad <= tolerance["goal_angle_rad"] * math.sqrt(3) * 1.0001
    else:
        error_m = error_rad = None
        within = all(abs(final[n] - v) <= 1e-3 * 1.0001 for n, v in goal["joints"].items())
    status = "pass" if within and not invalid else "fail"
    return {**found, "status": status, "final_tcp": tcp, "position_error_m": error_m,
            "angle_error_rad": error_rad,
            "summary": f"{checked} waypoints checked, {len(invalid)} in collision; final TCP "
                       f"error {error_m if error_m is None else f'{error_m:.2e} m'}"}


def one_prefix(prefix, cases, env, logs):
    """Start move_group with this prefix and run every case. Returns the steps."""
    import rclpy
    from rclpy.node import Node

    steps = []
    log = open(logs / f"move_group{('-' + prefix) if prefix else ''}.log", "w")
    # ros2 launch refuses an empty value: no prefix is the default.
    arguments = [f"prefix:={prefix}"] if prefix else []
    launch = subprocess.Popen(["ros2", "launch", cases["package"], "move_group.launch.py",
                               *arguments], env=env, stdout=log,
                              stderr=subprocess.STDOUT, start_new_session=True)
    rclpy.init()
    node = Node("rdsa_moveit_check")
    try:
        client = Client(node)
        missing = client.ready(time.monotonic() + WAIT_S)
        if missing or launch.poll() is not None:
            log.flush()
            text = Path(log.name).read_text(errors="replace")
            steps.append(step("load", "fail", "move_group did not offer its services",
                              missing=missing, log=text[-LOG_TAIL:]))
            return steps
        steps.append(step("load", "pass", f"move_group offers {', '.join(SERVICES)}"))
        steps.append(groups(node, prefix, cases))
        tolerance = cases["tolerance"]
        compared = []
        for case in cases["fk"]:
            links = sorted(case["expected"])
            poses, code = fk(client, case["joints"], links, prefix, cases["root"])
            if poses is None:
                compared.append({"label": case["label"], "status": "fail", "error_code": code})
                continue
            worst_m = max(distance(poses[k]["xyz"], case["expected"][k]["xyz"]) for k in links)
            worst_rad = max(angle_between(poses[k]["quat"], case["expected"][k]["quat"])
                            for k in links)
            within = worst_m <= tolerance["position_m"] and worst_rad <= tolerance["angle_rad"]
            # A control case holds a deliberately wrong expectation: it must not match.
            ok = within != bool(case.get("expect_mismatch"))
            compared.append({"label": case["label"], "status": "pass" if ok else "fail",
                             "matched": within, "position_error_m": worst_m,
                             "angle_error_rad": worst_rad, "observed": poses})
        bad = [c["label"] for c in compared if c["status"] != "pass"]
        steps.append(step("fk", "fail" if bad else "pass",
                          f"{len(compared)} joint vectors, TCP and flange against the expected "
                          f"poses; {len(bad)} off" + (f": {', '.join(bad)}" if bad else ""),
                          cases=compared))
        attempts = int(cases.get("attempts", 3))
        reference = cases["plan"]
        scene(client, reference.get("scene", []), cases["root"])
        start_ok, start_contacts = valid(client, reference["start"], prefix)
        outcome = plan(client, reference["start"], reference["goal"], prefix, cases, attempts)
        if not start_ok:
            steps.append(step("plan", "fail", "the start state is in collision",
                              contacts=start_contacts))
        elif not outcome["success"]:
            steps.append(step("plan", "fail", "no plan to the reachable goal", **outcome))
        else:
            judged = judge_plan(client, outcome, reference["start"], reference["goal"],
                                prefix, cases)
            steps.append(step("plan", judged.pop("status"), judged.pop("summary"),
                              start=reference["start"], goal=reference["goal"],
                              scene=reference.get("scene", []), tries=outcome["tries"],
                              duration_s=outcome["duration_s"],
                              waypoints=len(outcome["waypoints"]), **judged))
        far = plan(client, reference["start"], {"tcp": cases["unreachable"]}, prefix, cases, 1)
        steps.append(step("unreachable", "fail" if far["success"] else "pass",
                          "a goal out of reach was planned" if far["success"] else
                          f"refused with error code {far['tries'][-1]['error_code']}",
                          goal=cases["unreachable"], tries=far["tries"]))
        # A box where the goal puts the TCP: the goal is now in collision and must be refused.
        tcp_goal = reference["goal"].get("tcp") or {}
        box = {"id": "rdsa_blocker", "size": [0.12, 0.12, 0.12],
               "xyz": tcp_goal.get("xyz") or cases.get("blocker_xyz")}
        if box["xyz"] is None:
            steps.append(step("collision", "not_run", "no goal position to block"))
        else:
            scene(client, [box], cases["root"])
            goal_joints = reference.get("goal_joints") or reference["goal"].get("joints") \
                or (outcome.get("waypoints") or [{}])[-1]
            goal_ok, goal_contacts = valid(client, {**reference["start"], **goal_joints},
                                           prefix)
            blocked = plan(client, reference["start"], {"joints": goal_joints}, prefix,
                           cases, 1)
            scene(client, [box], cases["root"], remove=True)
            ok = not goal_ok and not blocked["success"] and any(
                "rdsa_blocker" in pair for pair in goal_contacts)
            steps.append(step("collision", "pass" if ok else "fail",
                              f"goal in a box: valid={goal_ok}, planned={blocked['success']}",
                              box=box, contacts=goal_contacts, tries=blocked["tries"]))
        scene(client, reference.get("scene", []), cases["root"], remove=True)
    finally:
        node.destroy_node()
        rclpy.shutdown()
        try:
            os.killpg(launch.pid, signal.SIGINT)
            launch.wait(timeout=20)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(launch.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        log.close()
        steps.insert(0, plugin_step(Path(log.name)))  # also when a step returned early
    return steps


def plugin_step(path):
    """From the whole log, once move_group has stopped and launch has written everything."""
    text = path.read_text(errors="replace")
    plugins = [line for line in text.splitlines()
               if any(marker in line.lower() for marker in PLUGIN_ERRORS)]
    if not plugins:
        return step("plugins", "pass", "no plugin failed to load")
    return step("plugins", "fail", "move_group could not load a plugin of the configuration",
                diagnostics=[{"code": "PLANNING_PLUGIN_MISSING", "category": "environment",
                              "message": line.strip()[:300],
                              "next_action": "Install the plugin's package, or correct the "
                                             "name in config/*.yaml."} for line in plugins[:10]])


def groups(node, prefix, cases):
    """The SRDF that move_group loaded: groups, chain and end effector with this prefix."""
    import rclpy
    from rcl_interfaces.srv import GetParameters

    client = node.create_client(GetParameters, "/move_group/get_parameters")
    if not client.wait_for_service(timeout_sec=20):
        return step("groups", "fail", "move_group has no parameter service")
    future = client.call_async(GetParameters.Request(names=["robot_description_semantic"]))
    rclpy.spin_until_future_complete(node, future, timeout_sec=20)
    values = future.result().values if future.done() and future.result() else []
    if not values or not values[0].string_value:
        return step("groups", "fail", "move_group has no robot_description_semantic")
    srdf = ET.fromstring(values[0].string_value)
    chain = srdf.find("group[@name='arm']/chain")
    expected = {"base_link": prefix + cases["base_link"],
                "tip_link": prefix + cases.get("tip_link", cases["flange_link"])}
    observed = {key: chain.get(key) for key in expected} if chain is not None else None
    problems = []
    if observed != expected:
        problems.append(f"chain {observed} is not {expected}")
    effector = srdf.find("end_effector")
    if cases.get("gripper") and (effector is None or
                                 effector.get("parent_link") != prefix + cases["flange_link"]):
        problems.append("the end effector is not on the flange")
    names = [g.get("name") for g in srdf.findall("group")]
    return step("groups", "fail" if problems else "pass",
                "; ".join(problems) or f"groups {', '.join(names)}, chain "
                f"{expected['base_link']} to {expected['tip_link']}", groups=names,
                chain=observed, end_effector=None if effector is None else dict(effector.attrib))


def main():
    export, workspace, cases_path, out = map(Path, sys.argv[1:5])
    cases = json.loads(cases_path.read_text())
    report = {"steps": [], "versions": versions(), "planning_only": True}

    def finish(code=0):
        out.write_text(json.dumps(report, indent=1) + "\n")
        return code

    missing = [name for name in NEEDED if package_version(name) is None]
    if missing or shutil.which("colcon") is None:
        report["steps"].append(step("runtime", "not_run", "MoveIt or colcon is missing",
                                    missing=missing))
        return finish(2)
    packages = [p.parent for p in sorted(export.glob("*/package.xml"))]
    moveit = [p for p in packages if p.name.endswith("_moveit_config")]
    if len(moveit) != 1:
        report["steps"].append(step("build", "fail", "no single *_moveit_config package"))
        return finish(1)
    cases["package"] = moveit[0].name
    (workspace / "src").mkdir(parents=True)
    for package in packages:
        shutil.copytree(package, workspace / "src" / package.name)
    env = {key: value for key, value in os.environ.items()}
    env["ROS_DOMAIN_ID"] = str(1 + os.getpid() % 101)
    env["ROS_AUTOMATIC_DISCOVERY_RANGE"] = "LOCALHOST"
    env["PYTHONUNBUFFERED"] = "1"
    env["RCUTILS_LOGGING_BUFFERED_STREAM"] = "0"
    done = subprocess.run(["colcon", "build", "--parallel-workers", "1", "--packages-up-to",
                           moveit[0].name], cwd=workspace, env=env, capture_output=True,
                          text=True, check=False)
    if done.returncode != 0:
        report["steps"].append(step("build", "fail", "colcon build failed",
                                    log=(done.stdout + done.stderr)[-LOG_TAIL:]))
        return finish(1)
    report["steps"].append(step("build", "pass", f"built {', '.join(p.name for p in packages)} "
                                "with one worker"))
    source = subprocess.run(["bash", "-c", f"source {workspace}/install/setup.bash && env -0"],
                            env=env, capture_output=True, check=True)
    env = dict(line.split("=", 1) for line in source.stdout.decode().split("\0") if "=" in line)
    os.environ.update(env)
    logs = workspace / "logs"
    logs.mkdir()
    for prefix in cases.get("prefixes", [""]):
        for found in one_prefix(prefix, cases, env, logs):
            found["prefix"] = prefix
            report["steps"].append(found)
    report["steps"].append(step("execution", "not_run", "planning only: no controllers and no "
                                "execution interface; a plan is not evidence that a robot can "
                                "follow it"))
    failed = any(s["status"] == "fail" for s in report["steps"])
    return finish(1 if failed else 0)


if __name__ == "__main__":
    sys.exit(main())
