#!/usr/bin/env python3
# mypy: ignore-errors
# (A program for the Python of ROS: rclpy and tf2_ros are not typed, and rdsa is not imported.)
"""Jazzy as a runtime of the paired gate (#316): build the delivered package in a fresh
workspace and read TF at every joint vector of an oracle.

    python3 rdsa/rdsa/verify/tf_capture.py PACKAGE WORKSPACE ORACLE OUT

PACKAGE is the package folder as exported (with package.xml); WORKSPACE must not exist.
Needs a sourced ROS 2 with colcon, xacro, robot_state_publisher and tf2_ros.

1. Copy PACKAGE to WORKSPACE/src and run colcon build --parallel-workers 1 for it alone.
2. Expand its urdf/*.urdf.xacro from the install space and start robot_state_publisher on it.
3. For each vector of the oracle, publish /joint_states with the oracle's independent joints
   only, stamped anew, so that robot_state_publisher works out mimic joints itself, and look up
   world -> each frame of the oracle at that stamp.
4. Write OUT: status ran, failed (the build or the launch failed) or not_run; the poses per
   vector and runtime frame name; type, limits and mimic of each joint of the expanded URDF;
   the ROS distribution and the versions of colcon, xacro and robot_state_publisher.

Nothing here judges a pose: rdsa.verify.runtime_gate compares OUT with the oracle.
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

SECONDS = 20  # per vector, until TF has every frame at the new stamp
RESTAMP_S = 0.25
DOMAIN = os.environ.get("RDSA_GATE_ROS_DOMAIN_ID")


def package_version(name: str) -> str | None:
    try:
        from ament_index_python.packages import get_package_share_directory

        xml = ET.parse(Path(get_package_share_directory(name), "package.xml"))
        return xml.findtext("version")
    except Exception:
        return None


def versions() -> list[dict]:
    found = [{"name": "ros2", "version": os.environ.get("ROS_DISTRO")}]
    for name in ("robot_state_publisher", "xacro", "tf2_ros"):
        found.append({"name": name, "version": package_version(name)})
    done = subprocess.run(["colcon", "version-check"], capture_output=True, text=True,
                          check=False)
    line = next((row for row in done.stdout.splitlines() if row.startswith("colcon-core")), "")
    found.append({"name": "colcon-core", "version": line.split()[1] if line else None})
    return found


def joints_of(urdf: str) -> dict[str, dict]:
    found = {}
    for joint in ET.fromstring(urdf).findall("joint"):
        kind = joint.get("type")
        if kind == "fixed":
            continue
        limit, mimic = joint.find("limit"), joint.find("mimic")
        entry = {"type": kind}
        if limit is not None and kind != "continuous":
            entry["lower"] = float(limit.get("lower", 0))
            entry["upper"] = float(limit.get("upper", 0))
        if mimic is not None:
            entry["mimic"] = mimic.get("joint")
        found[joint.get("name")] = entry
    return found


def capture(urdf: str, oracle: dict, env: dict) -> dict:
    import rclpy
    from rclpy.node import Node
    from rclpy.time import Time
    from sensor_msgs.msg import JointState
    from tf2_ros import Buffer, TransformListener

    # A ROS domain of its own, so that no other robot on this machine is heard.
    domain = str(DOMAIN or (os.getpid() % 200 + 20))
    env = {**env, "ROS_DOMAIN_ID": domain, "ROS_AUTOMATIC_DISCOVERY_RANGE": "LOCALHOST"}
    os.environ.update({"ROS_DOMAIN_ID": domain, "ROS_AUTOMATIC_DISCOVERY_RANGE": "LOCALHOST"})
    frames = sorted({names.get("tf") or next(iter(names.values()))
                     for names in oracle["frames"].values()})
    rsp = subprocess.Popen(["ros2", "run", "robot_state_publisher", "robot_state_publisher",
                            "--ros-args", "-p", f"robot_description:={urdf}"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env,
                           start_new_session=True)
    rclpy.init()
    cases = {}
    missing = {}
    absent: set = set()
    try:
        node = Node("rdsa_runtime_gate")
        publisher = node.create_publisher(JointState, "joint_states", 10)
        buffer = Buffer()
        TransformListener(buffer, node)
        for case in oracle["cases"]:
            message = JointState()
            message.name = list(case["joints"])
            message.position = [float(v) for v in case["joints"].values()]
            found, end, restamp = {}, time.monotonic() + SECONDS, 0.0
            # A frame that TF never had in an earlier vector, such as the link of a joint
            # without a state, is not waited for again.
            wanted = set(frames) - absent
            while time.monotonic() < end and not wanted <= set(found):
                # robot_state_publisher drops joint states stamped within its publish interval
                # of the last one it used, so a vector that is not in TF yet is stamped anew;
                # every frame of a vector is looked up at that one stamp.
                if time.monotonic() >= restamp:
                    message.header.stamp = node.get_clock().now().to_msg()
                    stamp = Time.from_msg(message.header.stamp)
                    found, restamp = {}, time.monotonic() + RESTAMP_S
                publisher.publish(message)
                rclpy.spin_once(node, timeout_sec=0.05)
                for frame in frames:
                    if frame in found:
                        continue
                    try:
                        t = buffer.lookup_transform(oracle["root_frame"], frame, stamp)
                    except Exception:
                        continue
                    found[frame] = {
                        "xyz": [t.transform.translation.x, t.transform.translation.y,
                                t.transform.translation.z],
                        "quat": [t.transform.rotation.x, t.transform.rotation.y,
                                 t.transform.rotation.z, t.transform.rotation.w]}
            cases[case["label"]] = found
            if len(found) < len(frames):
                missing[case["label"]] = sorted(set(frames) - set(found))
                absent |= set(frames) - set(found)
        node.destroy_node()
    finally:
        rclpy.shutdown()
        # ros2 run starts the node as a child: stop the whole group, or an old robot keeps
        # publishing into the next capture.
        os.killpg(rsp.pid, signal.SIGINT)
        try:
            rsp.wait(10)
        except subprocess.TimeoutExpired:
            os.killpg(rsp.pid, signal.SIGKILL)
            rsp.wait(5)
    return {"cases": cases, "missing": missing}


def main(package: Path, workspace: Path, oracle_path: Path, out: Path) -> int:
    oracle = json.loads(oracle_path.read_text())
    result = {"schema": "rdsa.tf-capture", "version": "1.0", "status": "failed",
              "oracle": oracle.get("digest"), "package": package.name, "runtimes": versions()}

    def finish(code: int) -> int:
        out.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
        return code

    if workspace.exists():
        result["reason"] = f"{workspace} exists: the build needs a fresh workspace"
        return finish(1)
    (workspace / "src").mkdir(parents=True)
    shutil.copytree(package, workspace / "src" / package.name)
    build = subprocess.run(["colcon", "build", "--parallel-workers", "1", "--packages-select",
                            package.name], cwd=workspace, capture_output=True, text=True,
                           check=False)
    result["build"] = {"command": f"colcon build --parallel-workers 1 --packages-select "
                                  f"{package.name}", "returncode": build.returncode}
    if build.returncode:
        result["reason"] = "colcon build failed"
        result["log"] = (build.stdout + build.stderr)[-4000:]
        return finish(1)
    install = workspace / "install" / package.name
    env = {**os.environ, "AMENT_PREFIX_PATH": f"{install}:" + os.environ.get(
        "AMENT_PREFIX_PATH", "")}  # as install/setup.bash sets it
    share = install / "share" / package.name
    sources = sorted((share / "urdf").glob("*.urdf.xacro"))
    if len(sources) != 1:
        result["reason"] = f"{len(sources)} urdf/*.urdf.xacro files in the installed package"
        return finish(1)
    expanded = subprocess.run(["xacro", str(sources[0])], capture_output=True, text=True,
                              env=env, check=False)
    if expanded.returncode:
        result["reason"] = "xacro failed"
        result["log"] = expanded.stderr[-4000:]
        return finish(1)
    urdf = expanded.stdout
    result["joints"] = joints_of(urdf)
    result["xacro"] = sources[0].name
    found = capture(urdf, oracle, env)
    result.update(found)
    result["status"] = "ran"
    return finish(0)


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    sys.exit(main(*(Path(a).resolve() for a in sys.argv[1:])))
