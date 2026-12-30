#!/usr/bin/env python3
"""Check a downloaded package that is built and sourced.

    python3 tests/check_package.py ur3_robotiq_2f85_bringup

Its xacro file must give the robot that the assistant showed, all meshes must be there, and the
launch file must publish every link in TF, with and without a prefix, and start its sliders in the
pose of config/pose.yaml.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import rclpy
import yaml
from ament_index_python.packages import get_package_share_directory
from rclpy.qos import DurabilityPolicy, QoSProfile
from sensor_msgs.msg import JointState
from tf2_msgs.msg import TFMessage

SECONDS = 60


def expand(path: Path, prefix: str) -> str:
    return subprocess.run(["xacro", str(path), f"prefix:={prefix}"], check=True, text=True,
                          capture_output=True).stdout


def check_meshes(robot: ET.Element) -> int:
    names = {mesh.get("filename") for mesh in robot.iter("mesh")}
    for name in names:
        package, _, relative = name.removeprefix("package://").partition("/")
        start = Path(get_package_share_directory(package), relative).read_bytes()[:2]
        assert start and start != b"\x1f\x8b", f"{name} is empty or still compressed"
    return len(names)


def check_frames(package: str, prefix: str, links: set[str]) -> None:
    """Launch the package, and wait until TF has all of these links."""
    node = rclpy.create_node("check_package")
    seen: set[str] = set()

    def receive(message: TFMessage) -> None:
        for transform in message.transforms:
            seen.update((transform.header.frame_id, transform.child_frame_id))

    once = QoSProfile(depth=100, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(TFMessage, "/tf", receive, 100)
    node.create_subscription(TFMessage, "/tf_static", receive, once)
    process = launch(package, prefix)
    try:
        end = time.monotonic() + SECONDS
        while links - seen and time.monotonic() < end:
            rclpy.spin_once(node, timeout_sec=0.2)
        assert not links - seen, f"not in TF: {sorted(links - seen)}"
        assert not seen - links, f"in TF, but not in the robot: {sorted(seen - links)}"
    finally:
        stop(process)
        node.destroy_node()


def launch(package: str, prefix: str) -> subprocess.Popen:
    return subprocess.Popen(
        ["ros2", "launch", package, "view.launch.py", "rviz:=false",
         *([f"prefix:={prefix}"] if prefix else [])],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, start_new_session=True)


def stop(process: subprocess.Popen) -> None:
    os.killpg(process.pid, signal.SIGINT)
    process.wait(20)


def a_pose(robot: ET.Element) -> dict[str, float]:
    """A pose away from zero, within the limits of each moving joint."""
    pose = {}
    for joint in robot.iter("joint"):
        limit = joint.find("limit")
        if joint.get("type") in ("revolute", "prismatic") and limit is not None \
                and joint.find("mimic") is None:
            low, high = float(limit.get("lower", 0)), float(limit.get("upper", 0))
            pose[joint.get("name")] = round(low + 0.3 * (high - low), 4)
    return pose


def check_pose(package: str, robot: ET.Element, prefix: str) -> int:
    """#219: the sliders start in the pose of config/pose.yaml, which the browser writes."""
    path = Path(get_package_share_directory(package), "config", "pose.yaml")
    kept = path.read_text()
    pose = a_pose(robot)
    path.write_text(yaml.safe_dump(pose))
    node = rclpy.create_node("check_pose")
    heard: dict[str, float] = {}

    def receive(message: JointState) -> None:
        heard.update(zip(message.name, message.position, strict=False))

    node.create_subscription(JointState, "/joint_states", receive, 10)
    process = launch(package, prefix)
    try:
        wanted = {prefix + joint: value for joint, value in pose.items()}
        end = time.monotonic() + SECONDS
        while set(wanted) - set(heard) and time.monotonic() < end:
            rclpy.spin_once(node, timeout_sec=0.2)
        # The sliders of joint_state_publisher_gui have 10000 steps over the range of a joint,
        # so a value is off by up to one step: 0.0013 rad for a range of 4 pi.
        spans = {prefix + joint.get("name"): float(limit.get("upper", 0)) -
                 float(limit.get("lower", 0))
                 for joint in robot.iter("joint") if (limit := joint.find("limit")) is not None}
        wrong = {j: (v, heard.get(j)) for j, v in wanted.items()
                 if heard.get(j) is None or abs(heard[j] - v) > max(1e-3, 2 * spans[j] / 10000)}
        assert not wrong, f"not in the pose of pose.yaml (wanted, heard): {wrong}"
    finally:
        stop(process)
        node.destroy_node()
        path.write_text(kept)
    return len(pose)


def check_srdf(package: str, robot: ET.Element) -> int:
    """#217: the starter SRDF names only links and joints of the robot."""
    links = {link.get("name") for link in robot.iter("link")}
    joints = {joint.get("name") for joint in robot.iter("joint")}
    found = 0
    for path in Path(get_package_share_directory(package), "config").glob("*.srdf"):
        srdf = ET.parse(path).getroot()
        named = {e.get(key) for e in srdf.iter() for key in ("link1", "link2", "base_link",
                                                                "tip_link", "parent_link")
                 if e.get(key)} | {e.get("name") for e in srdf.iter("link")}
        assert named <= links, f"{path.name} names links that are not there: {named - links}"
        moved = {e.get("name") for e in srdf.iter("joint")}
        assert moved <= joints, f"{path.name} names joints that are not there: {moved - joints}"
        found += 1
    return found


def main() -> int:
    package = sys.argv[1]
    folder = Path(get_package_share_directory(package), "urdf")
    source, = folder.glob("*.urdf.xacro")
    shown = ET.canonicalize(source.with_suffix("").read_text(), strip_text=True)
    now = expand(source, "")
    assert ET.canonicalize(now, strip_text=True) == shown, "xacro gives another robot than shown"
    print(f"{package}: the robot that was shown, with {check_meshes(ET.fromstring(now))} meshes")
    print(f"{package}: {check_srdf(package, ET.fromstring(now))} SRDF files, of this robot")
    rclpy.init()
    links = {link.get("name") for link in ET.fromstring(now).findall("link")}
    for prefix in ("", "left_"):
        robot = ET.fromstring(expand(source, prefix))
        named = {link.get("name") for link in robot.findall("link")}
        assert named == {"world"} | {prefix + link for link in links - {"world"}}, named
        check_frames(package, prefix, named)
        print(f"{package}: {len(named)} links in TF with the prefix {prefix!r}")
        moved = check_pose(package, ET.fromstring(now), prefix)
        print(f"{package}: the sliders start in the pose of pose.yaml, {moved} joints")
    return 0


if __name__ == "__main__":
    sys.exit(main())
