#!/usr/bin/env python3
# mypy: ignore-errors
# (A program for the Python of ROS: rclpy and moveit_msgs are not typed, and rdsa is not imported.)
"""Plan and execute with a MoveIt configuration on its mock controllers (#463).

    python3 rdsa/rdsa/verify/execute_check.py EXPORT WORKSPACE CASES OUT

EXPORT is the folder of a moveit_config export with execution mock: the description package,
<robot>_control and <robot>_moveit_config. WORKSPACE must not exist. CASES is JSON:

    {"prefixes": ["", "left_"],
     "controllers": {"arm_controller": [joint, ...], ...},
     "arm": {"home": {joint: value}, "goal": {joint: value}},
     "gripper": {"goal": {leader: value}, "mimic": {follower: [leader, multiplier, offset]}}
                or null,
     "tolerance": {"position": 0.002}, "velocity_scaling": 0.5, "acceleration_scaling": 0.5}

Names have no prefix; each run puts its prefix before them. For each prefix it starts
execute.launch.py (rviz:=false), sends goals to move_group's MoveGroup action with plan_only
false, so that move_group plans, times and executes them on the mock's trajectory controllers,
and compares /joint_states afterwards with each goal. Then it counts the publishers of
/robot_description and /joint_states, reads the log for a description without its ros2_control
tag, deactivates the arm controller and requires the next execution to fail. Mock hardware only.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from control_check import call, controllers, spin_until
from moveit_check import package_version, plugin_step, step

NEEDED = ("moveit_ros_move_group", "moveit_kinematics", "moveit_planners_ompl",
          "moveit_configs_utils", "moveit_simple_controller_manager", "controller_manager",
          "joint_trajectory_controller", "joint_state_broadcaster", "xacro")
WAIT_S = 90
LOG_TAIL = 4000
SUCCESS = 1
CONTROL_FAILED = -4
# move_group checks per execution that it sees the controller's action server. Right after it
# starts, DDS discovery may not have reached it yet, although the server runs: then it logs this.
NOT_DISCOVERED = "action client not connected to action server"
SETTLE_S = 3.0


def versions():
    return [{"name": "ros2", "version": os.environ.get("ROS_DISTRO")},
            *({"name": name, "version": package_version(name)} for name in NEEDED)]


def move(node, client, group, goal, prefix, cases, timeout=120.0):
    """MoveGroup with plan_only false: plan from the current state, time it, execute it."""
    import rclpy
    from moveit_msgs.action import MoveGroup
    from moveit_msgs.msg import Constraints, JointConstraint

    request = MoveGroup.Goal()
    motion = request.request
    motion.group_name = group
    motion.pipeline_id = "ompl"
    motion.planner_id = "RRTConnectkConfigDefault"
    motion.allowed_planning_time = 5.0
    motion.num_planning_attempts = 3
    motion.max_velocity_scaling_factor = float(cases["velocity_scaling"])
    motion.max_acceleration_scaling_factor = float(cases["acceleration_scaling"])
    motion.start_state.is_diff = True
    constraints = Constraints()
    for name, value in goal.items():
        constraints.joint_constraints.append(JointConstraint(
            joint_name=prefix + name, position=float(value), tolerance_above=1e-3,
            tolerance_below=1e-3, weight=1.0))
    motion.goal_constraints = [constraints]
    request.planning_options.plan_only = False
    request.planning_options.planning_scene_diff.is_diff = True
    request.planning_options.planning_scene_diff.robot_state.is_diff = True
    started = time.monotonic()
    sent = client.send_goal_async(request)
    rclpy.spin_until_future_complete(node, sent, timeout_sec=30.0)
    handle = sent.result() if sent.done() else None
    if handle is None or not handle.accepted:
        return {"accepted": False, "error_code": None}
    result = handle.get_result_async()
    rclpy.spin_until_future_complete(node, result, timeout_sec=timeout)
    if not result.done():
        return {"accepted": True, "error_code": None, "summary": "no result in time"}
    answer = result.result().result
    points = answer.planned_trajectory.joint_trajectory.points
    last = points[-1].time_from_start if points else None
    return {"accepted": True, "error_code": answer.error_code.val,
            "points": len(points), "seconds": round(time.monotonic() - started, 3),
            "duration_s": last.sec + last.nanosec * 1e-9 if last else None,
            "executed_points": len(answer.executed_trajectory.joint_trajectory.points)}


def reached(node, latest, goal, prefix, tolerance, settle_s=1.0):
    """The joint states after the motion against the goal."""
    spin_until(node, lambda: False, settle_s)
    errors = {name: (abs(latest[prefix + name] - value) if prefix + name in latest else None)
              for name, value in goal.items()}
    ok = all(e is not None and e <= tolerance for e in errors.values())
    return ok, errors


def undiscovered(log_path, log):
    log.flush()
    return log_path.read_text(errors="replace").lower().count(NOT_DISCOVERED)


def move_once_more(node, action, group, goal, prefix, cases, log_path, log):
    """A motion; once more if move_group had not yet discovered the controller's action server
    (a start-up race of DDS discovery, not a fault of the configuration). The retry is
    reported."""
    before = undiscovered(log_path, log)
    outcome = move(node, action, group, goal, prefix, cases)
    if outcome.get("error_code") != CONTROL_FAILED:
        return outcome
    spin_until(node, lambda: False, 1.0)  # launch writes the log line a little later
    if undiscovered(log_path, log) > before:
        spin_until(node, lambda: False, SETTLE_S)
        outcome = {**move(node, action, group, goal, prefix, cases),
                   "retried": "move_group had not yet discovered the controller's action server"}
    return outcome


def judge(outcome, ok, errors, label):
    timed = (outcome.get("duration_s") or 0) > 0
    worst = max((e for e in errors.values() if e is not None), default=None)
    status = "pass" if outcome.get("error_code") == SUCCESS and timed and ok else "fail"
    return status, (f"{label}: error code {outcome.get('error_code')}, "
                    f"{outcome.get('points')} points over {outcome.get('duration_s')} s, "
                    f"largest joint error {worst}")


def one_prefix(prefix, cases, env, logs):
    import rclpy
    from control_msgs.action import FollowJointTrajectory
    from controller_manager_msgs.srv import ListControllers, SwitchController
    from moveit_msgs.action import MoveGroup
    from rclpy.action import ActionClient
    from rclpy.node import Node
    from sensor_msgs.msg import JointState

    steps = []
    log_path = logs / f"execute{('-' + prefix) if prefix else ''}.log"
    log = open(log_path, "w")
    arguments = ["rviz:=false", *([f"prefix:={prefix}"] if prefix else [])]
    launch = subprocess.Popen(["ros2", "launch", cases["package"], "execute.launch.py",
                               *arguments], env=env, stdout=log, stderr=subprocess.STDOUT,
                              start_new_session=True)
    rclpy.init()
    node = Node("rdsa_execute_check")
    latest = {}

    def on_state(message):
        latest.update(zip(message.name, message.position, strict=False))

    node.create_subscription(JointState, "/joint_states", on_state, 10)
    listing = node.create_client(ListControllers, "/controller_manager/list_controllers")
    switch = node.create_client(SwitchController, "/controller_manager/switch_controller")
    action = ActionClient(node, MoveGroup, "/move_action")
    tolerance = float(cases["tolerance"]["position"])
    try:
        ready = action.wait_for_server(timeout_sec=WAIT_S) and launch.poll() is None
        if not ready:
            log.flush()
            steps.append(step("load", "fail", "move_group offers no /move_action",
                              log=log_path.read_text(errors="replace")[-LOG_TAIL:]))
            return steps
        steps.append(step("load", "pass", "move_group offers /move_action"))
        wanted = ["joint_state_broadcaster", *cases["controllers"]]
        active = spin_until(node, lambda: all(controllers(node, listing).get(n) == "active"
                                              for n in wanted), WAIT_S)
        states = controllers(node, listing)
        steps.append(step("controllers", "pass" if active else "fail",
                          ", ".join(f"{n}: {states.get(n, 'missing')}" for n in wanted),
                          states=states))
        if not active:
            return steps
        spin_until(node, lambda: all(prefix + n in latest for n in cases["arm"]["goal"]), 20)
        for name in cases["controllers"]:
            ActionClient(node, FollowJointTrajectory, f"/{name}/follow_joint_trajectory") \
                .wait_for_server(timeout_sec=WAIT_S)
        spin_until(node, lambda: False, SETTLE_S)
        runs = []
        for label in ("goal", "home"):
            goal = cases["arm"][label]
            outcome = move_once_more(node, action, "arm", goal, prefix, cases, log_path, log)
            ok, errors = reached(node, latest, goal, prefix, tolerance)
            status, summary = judge(outcome, ok, errors, f"arm to {label}")
            runs.append({"label": label, "status": status, "summary": summary,
                         "goal": goal, "errors": errors, **outcome})
        bad = [r for r in runs if r["status"] != "pass"]
        steps.append(step("execute", "fail" if bad else "pass",
                          "; ".join(r["summary"] for r in runs), runs=runs))
        gripper = cases.get("gripper")
        if not gripper:
            steps.append(step("gripper", "not_run", "the tool has no actuated joint"))
        else:
            outcome = move_once_more(node, action, "gripper", gripper["goal"], prefix, cases,
                                     log_path, log)
            expected = dict(gripper["goal"])
            for follower, (leader, multiplier, offset) in gripper["mimic"].items():
                expected[follower] = multiplier * expected[leader] + offset
            ok, errors = reached(node, latest, expected, prefix, tolerance)
            status, summary = judge(outcome, ok, errors, "gripper with its mimic joints")
            steps.append(step("gripper", status, summary, goal=gripper["goal"],
                              expected=expected, errors=errors, **outcome))
        publishers = {topic: sorted(i.node_name for i in node.get_publishers_info_by_topic(topic))
                      for topic in ("/robot_description", "/joint_states")}
        single = publishers == {"/robot_description": ["robot_state_publisher"],
                                "/joint_states": ["joint_state_broadcaster"]}
        steps.append(step("publishers", "pass" if single else "fail",
                          f"publishers: {publishers}", publishers=publishers))
        # Deliberately broken: without the arm controller, an execution must fail.
        arm = next(iter(cases["controllers"]))
        request = SwitchController.Request(deactivate_controllers=[arm], strictness=2)
        call(node, switch, request)
        off = controllers(node, listing).get(arm)
        outcome = move(node, action, "arm", cases["arm"]["goal"], prefix, cases)
        still, errors = reached(node, latest, cases["arm"]["home"], prefix, tolerance)
        refused = off != "active" and outcome.get("error_code") not in (SUCCESS, None) and still
        steps.append(step("inactive", "pass" if refused else "fail",
                          f"{arm} {off}: execution error code {outcome.get('error_code')}, "
                          f"the arm stayed at home: {still}", errors=errors, **outcome,
                          diagnostics=[] if not refused else [{
                              "code": "PLANNING_EXECUTION_FAILED", "severity": "info",
                              "category": "artifact",
                              "message": "move_group reported the failed execution, as it "
                                         "must without its controller"}]))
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
        steps.insert(0, plugin_step(log_path))
        steps.append(description_step(log_path))
    return steps


def description_step(path):
    """ros2_control_node complains when the description it receives has no ros2_control tag:
    then a second, different description is published."""
    lines = [line for line in path.read_text(errors="replace").splitlines()
             if "ros2_control" in line and "tag" in line.lower() and
             any(word in line.lower() for word in ("no ", "not found", "missing"))]
    return step("description", "fail" if lines else "pass",
                "a description without its ros2_control tag was received" if lines else
                "every description had its ros2_control tag", lines=lines[:5])


def main():
    export, workspace, cases_path, out = map(Path, sys.argv[1:5])
    cases = json.loads(cases_path.read_text())
    report = {"steps": [], "versions": versions(), "mock_only": True}

    def finish(code=0):
        out.write_text(json.dumps(report, indent=1) + "\n")
        return code

    missing = [name for name in NEEDED if package_version(name) is None]
    if missing or shutil.which("colcon") is None:
        report["steps"].append(step("runtime", "not_run", "MoveIt, ros2_control or colcon is "
                                    "missing", missing=missing))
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
    env = dict(os.environ)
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
    report["steps"].append(step("hardware", "not_run", "mock hardware only: nothing here is "
                                "evidence that a real robot or its driver works"))
    failed = any(s["status"] == "fail" for s in report["steps"])
    return finish(1 if failed else 0)


if __name__ == "__main__":
    sys.exit(main())
