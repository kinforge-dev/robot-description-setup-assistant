#!/usr/bin/env python3
"""The Jazzy half of the #300 milestone: build the exported package in a fresh workspace and
compare TF with the independent reference poses of authored_reference.py.

    python3 tests/acceptance/authored_robot_ros.py OUT WORKSPACE

OUT is the folder authored_robot.py filled; WORKSPACE must not exist. Needs a sourced ROS 2
Jazzy with colcon, xacro and robot_state_publisher. For each joint vector of VECTORS it
publishes /joint_states, reads TF from world to the flange, the tool point and both pads, and
writes OUT/ros_report.json. Exits 1 if any pose is off by more than TOLERANCE_M.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import authored_reference as R


def tf_poses(vector, opening, timeout=20.0):
    import rclpy
    from rclpy.node import Node
    from sensor_msgs.msg import JointState
    from tf2_ros import Buffer, TransformListener

    node = Node("rdsa_demo_check")
    publisher = node.create_publisher(JointState, "joint_states", 10)
    buffer = Buffer()
    TransformListener(buffer, node)
    message = JointState()
    message.name = [*R.JOINTS, *R.FINGERS]
    message.position = [*vector, opening, opening]
    found, end = {}, time.time() + timeout
    while time.time() < end and len(found) < len(R.NAMES):
        message.header.stamp = node.get_clock().now().to_msg()
        publisher.publish(message)
        rclpy.spin_once(node, timeout_sec=0.05)
        stamp = message.header.stamp
        for key, link in R.NAMES.items():
            try:
                t = buffer.lookup_transform("world", link, rclpy.time.Time.from_msg(stamp))
            except Exception:
                continue
            found[key] = [t.transform.translation.x, t.transform.translation.y,
                          t.transform.translation.z]
    node.destroy_node()
    return found


def main(out: Path, workspace: Path) -> int:
    import rclpy

    report = json.loads((out / "report.json").read_text())
    package = out / "work" / report["delivery"]["ros2_description"]["path"]
    source = next(p for p in package.iterdir() if p.is_dir())
    (workspace / "src").mkdir(parents=True)
    shutil.copytree(source, workspace / "src" / source.name)
    build = subprocess.run(["colcon", "build", "--parallel-workers", "1", "--packages-select",
                            source.name], cwd=workspace, capture_output=True, text=True,
                           check=False)
    result = {"package": source.name, "build": "pass" if build.returncode == 0 else "fail",
              "tolerance_m": R.TOLERANCE_M, "vectors": {}}
    if build.returncode:
        result["build_log"] = build.stdout[-2000:] + build.stderr[-2000:]
    else:
        import os

        share = workspace / "install" / source.name / "share" / source.name
        env = {**os.environ, "AMENT_PREFIX_PATH": f"{workspace / 'install' / source.name}:"
               + os.environ.get("AMENT_PREFIX_PATH", "")}  # as install/setup.bash sets it
        urdf = subprocess.run(["xacro", str(share / "urdf" / "demo_cell.urdf.xacro")],
                              capture_output=True, text=True, check=True, env=env).stdout
        rsp = subprocess.Popen(["ros2", "run", "robot_state_publisher", "robot_state_publisher",
                                "--ros-args", "-p", f"robot_description:={urdf}"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        rclpy.init()
        try:
            for name, (vector, opening) in R.VECTORS.items():
                want = R.poses(vector, opening)
                got = tf_poses(vector, opening)
                rows = {}
                for key in R.NAMES:
                    if key not in got:
                        rows[key] = {"status": "fail", "reason": "no TF"}
                        continue
                    error = max(abs(a - b) for a, b in zip(got[key], want[key], strict=True))
                    rows[key] = {"status": "pass" if error <= R.TOLERANCE_M else "fail",
                                 "reference_m": want[key], "tf_m": got[key], "error_m": error}
                result["vectors"][name] = {"q_rad": vector, "jaw_m": opening, "poses": rows}
        finally:
            rclpy.shutdown()
            rsp.terminate()
            rsp.wait()
    passed = result["build"] == "pass" and all(
        row["status"] == "pass" for v in result["vectors"].values() for row in v["poses"].values())
    result["status"] = "pass" if passed else "fail"
    (out / "ros_report.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"build": result["build"], "status": result["status"], "worst_m": max(
        (row.get("error_m", 1.0) for v in result["vectors"].values()
         for row in v["poses"].values()), default=None)}))
    return 0 if passed else 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()))
