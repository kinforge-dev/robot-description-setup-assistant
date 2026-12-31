#!/usr/bin/env python3
# mypy: ignore-errors
# (A program for the Python of ROS: rclpy and control_msgs are not typed, and rdsa is not imported.)
"""Build a ros2_control mock configuration with its description in a fresh workspace, start the
controller manager on mock hardware and move every controller (#258). Never a real robot.

    python3 rdsa/rdsa/verify/control_check.py EXPORT WORKSPACE CASES OUT

EXPORT is the folder of a ros2_control_mock export: the description package and <robot>_control
beside it. WORKSPACE must not exist. CASES is JSON:

    {"prefixes": ["", "left_"],
     "commanded": [joint, ...], "states_only": [joint, ...],
     "controllers": {name: [joint, ...]},
     "targets": {name: {joint: value}}, "limits": {joint: [lower, upper]},
     "mimic": {follower: [leader, multiplier, offset]},
     "tolerance": {"position": 0.001}, "duration_s": 2.0}

Names have no prefix; each run puts its prefix before them. Each run has a ROS_DOMAIN_ID of its
own and sees only localhost. Writes OUT: each step with pass, fail or not_run, the interface
inventory and the state trace.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

NEEDED = ("controller_manager", "hardware_interface", "joint_trajectory_controller",
          "joint_state_broadcaster", "xacro", "robot_state_publisher")
WAIT_S = 60
LOG_TAIL = 4000
TRACE_EVERY_S = 0.05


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
    return [{"name": "ros2", "version": os.environ.get("ROS_DISTRO")},
            *({"name": name, "version": package_version(name)} for name in NEEDED)]


def spin_until(node, done, timeout):
    import rclpy

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if done():
            return True
        rclpy.spin_once(node, timeout_sec=0.1)
    return done()


def call(node, client, request, timeout=20.0):
    import rclpy

    if not client.wait_for_service(timeout_sec=timeout):
        return None
    future = client.call_async(request)
    rclpy.spin_until_future_complete(node, future, timeout_sec=timeout)
    return future.result() if future.done() else None


def controllers(node, client):
    from controller_manager_msgs.srv import ListControllers

    answer = call(node, client, ListControllers.Request())
    return {} if answer is None else {c.name: c.state for c in answer.controller}


def one_prefix(prefix, cases, env, logs):
    import rclpy
    from control_msgs.action import FollowJointTrajectory
    from controller_manager_msgs.srv import ListControllers, ListHardwareInterfaces
    from rclpy.action import ActionClient
    from rclpy.node import Node
    from sensor_msgs.msg import JointState
    from trajectory_msgs.msg import JointTrajectoryPoint

    steps = []
    log_path = logs / f"mock{('-' + prefix) if prefix else ''}.log"
    log = open(log_path, "w")
    arguments = [f"prefix:={prefix}"] if prefix else []  # ros2 launch refuses an empty value
    launch = subprocess.Popen(["ros2", "launch", cases["package"], "mock.launch.py",
                               *arguments], env=env, stdout=log, stderr=subprocess.STDOUT,
                              start_new_session=True)
    rclpy.init()
    node = Node("rdsa_control_check")
    latest = {}
    trace = []
    started = time.monotonic()

    def on_state(message):
        latest.update(zip(message.name, message.position, strict=False))
        if not trace or time.monotonic() - started - trace[-1]["t"] >= TRACE_EVERY_S:
            trace.append({"t": round(time.monotonic() - started, 3),
                          "position": {n[len(prefix):]: p for n, p in
                                       zip(message.name, message.position, strict=False)}})

    node.create_subscription(JointState, "/joint_states", on_state, 10)
    listing = node.create_client(ListControllers, "/controller_manager/list_controllers")
    interfaces = node.create_client(ListHardwareInterfaces,
                                    "/controller_manager/list_hardware_interfaces")
    try:
        wanted = ["joint_state_broadcaster", *cases["controllers"]]
        active = spin_until(node, lambda: all(controllers(node, listing).get(n) == "active"
                                              for n in wanted), WAIT_S)
        states = controllers(node, listing)
        steps.append(step("controllers", "pass" if active else "fail",
                          ", ".join(f"{n}: {states.get(n, 'missing')}" for n in wanted),
                          states=states))
        if not active:
            log.flush()
            steps[-1]["log"] = log_path.read_text(errors="replace")[-LOG_TAIL:]
            return steps
        answer = call(node, interfaces, ListHardwareInterfaces.Request())
        inventory = {"command": {}, "state": []}
        if answer is not None:
            inventory["command"] = {i.name: bool(i.is_claimed)
                                    for i in answer.command_interfaces}
            inventory["state"] = sorted(i.name for i in answer.state_interfaces)
        expected = {f"{prefix}{j}/position" for j in cases["commanded"]}
        found = set(inventory["command"])
        claimed = {name for name, is_claimed in inventory["command"].items() if is_claimed}
        followers = {f"{prefix}{j}/position" for j in cases["states_only"]}
        problems = []
        if found != expected:
            problems.append(f"command interfaces {sorted(found)} are not {sorted(expected)}")
        if claimed != expected:
            problems.append(f"claimed {sorted(claimed)}, expected {sorted(expected)}")
        if followers & found:
            problems.append(f"mimic joints have commands: {sorted(followers & found)}")
        missing_states = sorted(f"{prefix}{j}/{s}" for j in [*cases["commanded"],
                                                              *cases["states_only"]]
                                for s in ("position", "velocity")
                                if f"{prefix}{j}/{s}" not in inventory["state"])
        if missing_states:
            problems.append(f"state interfaces missing: {missing_states}")
        steps.append(step("interfaces", "fail" if problems else "pass",
                          "; ".join(problems) or f"{len(expected)} command interfaces, all "
                          "claimed; mimic joints have states only", inventory=inventory))
        # Move each controller to its target and watch the states.
        tolerance = cases["tolerance"]["position"]
        results = []
        for name, target in cases["targets"].items():
            client = ActionClient(node, FollowJointTrajectory,
                                  f"/{name}/follow_joint_trajectory")
            if not client.wait_for_server(timeout_sec=20):
                results.append({"controller": name, "status": "fail",
                                "summary": "no follow_joint_trajectory action"})
                continue
            start = {j: latest.get(prefix + j) for j in target}
            goal = FollowJointTrajectory.Goal()
            goal.trajectory.joint_names = [prefix + j for j in target]
            point = JointTrajectoryPoint(positions=[float(v) for v in target.values()])
            point.time_from_start.sec = int(cases["duration_s"])
            point.time_from_start.nanosec = int((cases["duration_s"] % 1) * 1e9)
            goal.trajectory.points = [point]
            first = len(trace)
            sent = client.send_goal_async(goal)
            rclpy.spin_until_future_complete(node, sent, timeout_sec=20)
            handle = sent.result()
            if handle is None or not handle.accepted:
                results.append({"controller": name, "status": "fail",
                                "summary": "the goal was refused"})
                continue
            outcome = handle.get_result_async()
            rclpy.spin_until_future_complete(node, outcome, timeout_sec=cases["duration_s"] + 20)
            spin_until(node, lambda: False, 0.5)  # a few more states
            code = outcome.result().result.error_code if outcome.done() else None
            final = {j: latest.get(prefix + j) for j in target}
            error = None if None in final.values() or None in start.values() else max(
                abs(final[j] - v) for j, v in target.items())
            window = trace[first:]
            bounded = []
            for sample in window:
                for joint, value in sample["position"].items():
                    if joint in target and joint in cases["limits"]:
                        lower, upper = cases["limits"][joint]
                        if start[joint] is None:
                            continue
                        low = min(start[joint], target[joint]) - tolerance
                        high = max(start[joint], target[joint]) + tolerance
                        if not (lower - tolerance <= value <= upper + tolerance
                                and low <= value <= high):
                            bounded.append({"t": sample["t"], "joint": joint, "value": value})
            ok = code == 0 and error is not None and error <= tolerance and not bounded
            results.append({"controller": name, "status": "pass" if ok else "fail",
                            "error_code": code, "start": start, "target": target,
                            "final": final, "max_error": error, "out_of_bounds": bounded[:10],
                            "samples": len(window)})
        bad = [r["controller"] for r in results if r["status"] != "pass"]
        steps.append(step("trajectory", "fail" if bad else "pass",
                          f"{len(results)} controllers moved to their targets within "
                          f"{tolerance} and between start and target"
                          + (f"; failed: {', '.join(bad)}" if bad else ""), results=results))
        # Mimic followers move with their leaders.
        mimic = []
        for follower, (leader, multiplier, offset) in cases.get("mimic", {}).items():
            have, lead = latest.get(prefix + follower), latest.get(prefix + leader)
            expected_value = None if lead is None else multiplier * lead + offset
            ok = have is not None and expected_value is not None and \
                abs(have - expected_value) <= tolerance
            mimic.append({"follower": follower, "leader": leader, "observed": have,
                          "expected": expected_value, "status": "pass" if ok else "fail"})
        if mimic:
            bad = [m["follower"] for m in mimic if m["status"] != "pass"]
            steps.append(step("mimic", "fail" if bad else "pass",
                              f"{len(mimic)} followers at multiplier * leader + offset",
                              followers=mimic))
        else:
            steps.append(step("mimic", "not_run", "no mimic joint"))
        # One publisher of /joint_states: the broadcaster, no slider window.
        publishers = [i.node_name for i in node.get_publishers_info_by_topic("/joint_states")]
        steps.append(step("publishers", "pass" if publishers == ["joint_state_broadcaster"]
                          else "fail", f"/joint_states publishers: {publishers}",
                          publishers=publishers))
        # A second controller on the same command interfaces must not become active.
        first_name, joints = next(iter(cases["controllers"].items()))
        parameters = logs / f"duplicate{('-' + prefix) if prefix else ''}.yaml"
        parameters.write_text(json.dumps({"rdsa_duplicate_controller": {"ros__parameters": {
            "type": "joint_trajectory_controller/JointTrajectoryController",
            "joints": [prefix + j for j in joints], "command_interfaces": ["position"],
            "state_interfaces": ["position", "velocity"]}}}))
        spawned = subprocess.run(["ros2", "run", "controller_manager", "spawner",
                                  "rdsa_duplicate_controller", "--param-file", str(parameters),
                                  "--controller-manager", "/controller_manager",
                                  "--controller-manager-timeout", "20"],
                                 env=env, capture_output=True, text=True, timeout=120,
                                 check=False)
        states = controllers(node, listing)
        refused = states.get("rdsa_duplicate_controller") != "active" and \
            states.get(first_name) == "active"
        steps.append(step("duplicate", "pass" if refused else "fail",
                          f"a second controller on the joints of {first_name}: "
                          f"{states.get('rdsa_duplicate_controller', 'not loaded')}, "
                          f"{first_name} {states.get(first_name)}",
                          spawner_exit=spawned.returncode,
                          spawner_log=(spawned.stdout + spawned.stderr)[-1500:],
                          diagnostics=[] if not refused else [{
                              "code": "CONTROL_INTERFACE_DUPLICATE", "severity": "info",
                              "category": "artifact",
                              "message": "the controller manager refused a second claim of "
                                         "the same command interfaces, as it must"}]))
        steps.append(step("trace", "pass", f"{len(trace)} samples of /joint_states",
                          samples=trace[:: max(1, len(trace) // 200)]))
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
    return steps


def main():
    export, workspace, cases_path, out = map(Path, sys.argv[1:5])
    cases = json.loads(cases_path.read_text())
    report = {"steps": [], "versions": versions(), "mock_only": True}

    def finish(code=0):
        out.write_text(json.dumps(report, indent=1) + "\n")
        return code

    missing = [name for name in NEEDED if package_version(name) is None]
    if missing or shutil.which("colcon") is None:
        report["steps"].append(step("runtime", "not_run", "ros2_control or colcon is missing",
                                    missing=missing))
        return finish(2)
    packages = [p.parent for p in sorted(export.glob("*/package.xml"))]
    control = [p for p in packages if p.name.endswith("_control")]
    if len(control) != 1:
        report["steps"].append(step("build", "fail", "no single *_control package"))
        return finish(1)
    cases["package"] = control[0].name
    (workspace / "src").mkdir(parents=True)
    for package in packages:
        shutil.copytree(package, workspace / "src" / package.name)
    env = dict(os.environ)
    env["ROS_DOMAIN_ID"] = str(1 + os.getpid() % 101)
    env["ROS_AUTOMATIC_DISCOVERY_RANGE"] = "LOCALHOST"
    env["PYTHONUNBUFFERED"] = "1"
    done = subprocess.run(["colcon", "build", "--parallel-workers", "1", "--packages-up-to",
                           control[0].name], cwd=workspace, env=env, capture_output=True,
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
