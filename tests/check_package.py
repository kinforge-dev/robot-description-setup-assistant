#!/usr/bin/env python3
"""Check a downloaded package that is built and sourced.

    python3 tests/check_package.py ur3_robotiq_2f85_bringup

Its xacro file must give the robot that the assistant showed, all meshes must be there, and the
launch file must publish every link in TF, with and without a prefix.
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
from ament_index_python.packages import get_package_share_directory
from rclpy.qos import DurabilityPolicy, QoSProfile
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
    launch = subprocess.Popen(
        ["ros2", "launch", package, "view.launch.py", "rviz:=false",
         *([f"prefix:={prefix}"] if prefix else [])],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, start_new_session=True)
    try:
        end = time.monotonic() + SECONDS
        while links - seen and time.monotonic() < end:
            rclpy.spin_once(node, timeout_sec=0.2)
        assert not links - seen, f"not in TF: {sorted(links - seen)}"
        assert not seen - links, f"in TF, but not in the robot: {sorted(seen - links)}"
    finally:
        os.killpg(launch.pid, signal.SIGINT)
        launch.wait(20)
        node.destroy_node()


def main() -> int:
    package = sys.argv[1]
    folder = Path(get_package_share_directory(package), "urdf")
    source, = folder.glob("*.urdf.xacro")
    shown = ET.canonicalize(source.with_suffix("").read_text(), strip_text=True)
    now = expand(source, "")
    assert ET.canonicalize(now, strip_text=True) == shown, "xacro gives another robot than shown"
    print(f"{package}: the robot that was shown, with {check_meshes(ET.fromstring(now))} meshes")
    rclpy.init()
    links = {link.get("name") for link in ET.fromstring(now).findall("link")}
    for prefix in ("", "left_"):
        robot = ET.fromstring(expand(source, prefix))
        named = {link.get("name") for link in robot.findall("link")}
        assert named == {"world"} | {prefix + link for link in links - {"world"}}, named
        check_frames(package, prefix, named)
        print(f"{package}: {len(named)} links in TF with the prefix {prefix!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
