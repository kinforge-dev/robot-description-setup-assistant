#!/usr/bin/env python3
# mypy: ignore-errors
# (A program for the Python of ROS, moved from tests/; its ElementTree lookups are not typed.)
"""Check a downloaded package that is built and sourced.

    python3 rdsa/rdsa/verify/check_package.py PACKAGE [--report FILE] [--expect FILE]

Its xacro file must give the robot that the assistant showed, all meshes must be there, and the
launch file must publish every link in TF, with and without a prefix, and start its sliders in the
pose of config/pose.yaml. Where TF puts each link must be where the URDF's own joints put it
(#266): names alone would not show a wrong fixed transform.

With --expect, a file of poses worked out without the URDF, such as
tests/acceptance/ur10e_robotiq_2f85_pedestal_large.json: the sliders start in its joint values,
and TF and the shipped URDF must put its frames where it says, within its tolerances.

With --report, the result of each check goes to a JSON file, in the shape of
rdsa.contracts.diagnostics.Check. Needs only the Python of ROS: ../export/kinematics.py is loaded
by its path, without rdsa or pydantic.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path

import rclpy
import yaml
from ament_index_python.packages import get_package_share_directory
from rclpy.qos import DurabilityPolicy, QoSProfile
from rclpy.time import Time
from sensor_msgs.msg import JointState
from tf2_msgs.msg import TFMessage
from tf2_ros import Buffer, TransformListener

SECONDS = 60
# TF against the URDF at the joint values that TF was made from: only rounding is allowed.
FK_POSITION_M = 1e-4
FK_ANGLE_RAD = 1e-4

_spec = importlib.util.spec_from_file_location(
    "kinematics", Path(__file__).resolve().parents[1] / "export" / "kinematics.py")
kinematics = importlib.util.module_from_spec(_spec)
sys.modules["kinematics"] = kinematics
_spec.loader.exec_module(kinematics)


class Failed(AssertionError):
    """A check that failed, with its diagnostics."""

    def __init__(self, message: str, diagnostics: list[dict] | None = None) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics or [{"code": "CHECK_FAILED", "severity": "error",
                                            "message": message}]


def expand(path: Path, prefix: str) -> str:
    done = subprocess.run(["xacro", str(path), f"prefix:={prefix}"], text=True,
                          capture_output=True, check=False)
    if done.returncode:
        error = done.stderr.strip().splitlines()[-1:] or ["no message"]
        raise Failed(f"xacro failed: {error[0]}", [{
            "code": "XACRO_FAILED", "severity": "error", "entity": path.name,
            "message": f"xacro failed: {error[0]}",
            "next_action": "Install the packages that it includes, from dependencies.repos"}])
    return done.stdout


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
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def stop(process: subprocess.Popen) -> None:
    os.killpg(process.pid, signal.SIGINT)
    try:
        process.wait(20)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(5)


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


def poses_in_tf(node, buffer: Buffer, frames: list[str]) -> dict[str, object]:
    """world -> frame for each frame, as TF has it now."""
    found = {}
    for frame in frames:
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if buffer.can_transform("world", frame, Time()):
                t = buffer.lookup_transform("world", frame, Time()).transform
                found[frame] = kinematics.Pose(
                    (t.translation.x, t.translation.y, t.translation.z),
                    (t.rotation.x, t.rotation.y, t.rotation.z, t.rotation.w))
                break
            rclpy.spin_once(node, timeout_sec=0.1)
    return found


def compare(expected: dict, observed: dict, what: str, position_m: float,
            angle_rad: float) -> str:
    """Raise Failed with one diagnostic per frame that is off. Gives the summary."""
    diagnostics = []
    worst = [0.0, 0.0]
    for frame, want in expected.items():
        got = observed.get(frame)
        if got is None:
            diagnostics.append({"code": "FRAME_MISSING", "severity": "error", "entity": frame,
                                "message": f"{frame} is not in {what}"})
            continue
        off = kinematics.distance(want.xyz, got.xyz)
        turn = kinematics.angle_between(want.quat, got.quat)
        worst = [max(worst[0], off), max(worst[1], turn)]
        if off > position_m or turn > angle_rad:
            diagnostics.append({
                "code": "FRAME_POSE_MISMATCH", "severity": "error", "entity": frame,
                "message": f"{frame} in {what} is {off:.6f} m and {turn:.6f} rad away",
                "expected": want.as_dict(), "observed": got.as_dict(), "evidence": what})
    summary = (f"{len(expected)} frames, largest error {worst[0]:.2e} m and {worst[1]:.2e} rad,"
               f" tolerance {position_m} m and {angle_rad} rad")
    if diagnostics:
        raise Failed(f"{what}: {len(diagnostics)} frames off; {summary}", diagnostics)
    return summary


def check_pose(package: str, robot: ET.Element, prefix: str,
               expect: dict | None = None) -> list[str]:
    """#219: the sliders start in the pose of config/pose.yaml, which the browser writes.

    #266: TF puts every link where the URDF's joints put it at the joint values heard, and
    the frames of expect where it says.
    """
    path = Path(get_package_share_directory(package), "config", "pose.yaml")
    kept = path.read_text()
    pose = expect["cases"]["moved"]["joints"] if expect else a_pose(robot)
    path.write_text(yaml.safe_dump(pose))
    node = rclpy.create_node("check_pose")
    buffer = Buffer()
    listener = TransformListener(buffer, node, spin_thread=False)
    heard: dict[str, float] = {}

    def receive(message: JointState) -> None:
        heard.update(zip(message.name, message.position, strict=False))

    node.create_subscription(JointState, "/joint_states", receive, 10)
    process = launch(package, prefix)
    said = []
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
        said.append(f"the sliders start in the pose of pose.yaml, {len(pose)} joints")
        # Let the sliders settle, then read TF and the joints it was made from.
        for _ in range(10):
            rclpy.spin_once(node, timeout_sec=0.1)
        values = dict(heard)
        urdf = expand(next(Path(get_package_share_directory(package), "urdf").glob(
            "*.urdf.xacro")), prefix)
        joints = kinematics.joints_of(urdf)
        links = sorted({link.get("name") for link in ET.fromstring(urdf).findall("link")}
                       - {"world"})
        tf = poses_in_tf(node, buffer, links)
        fk = {link: kinematics.link_pose(joints, link, values) for link in links}
        said.append("TF against the URDF: " + compare(fk, tf, "TF", FK_POSITION_M,
                                                       FK_ANGLE_RAD))
        if expect:
            frames = {prefix + name: kinematics.Pose(tuple(f["xyz"]), tuple(f["quat"]))
                      for name, f in expect["cases"]["moved"]["frames"].items()}
            tolerance = expect["tolerance"]
            said.append("TF against the expectation: " + compare(
                frames, tf, "TF", tolerance["position_m"], tolerance["angle_rad"]))
    finally:
        stop(process)
        del listener
        node.destroy_node()
        path.write_text(kept)
    return said


def check_expected(package: str, robot_id: str, expect: dict) -> str:
    """The URDF as shipped, without ROS: its frames where the expectation says, exactly."""
    shipped = Path(get_package_share_directory(package), "urdf", f"{robot_id}.urdf").read_text()
    said = []
    for name, case in expect["cases"].items():
        frames = {f: kinematics.Pose(tuple(v["xyz"]), tuple(v["quat"]))
                  for f, v in case["frames"].items()}
        found = {f: kinematics.link_pose(shipped, f, case["joints"]) for f in frames}
        said.append(f"{name}: " + compare(frames, found, f"urdf/{robot_id}.urdf",
                                          kinematics.POSITION_M, kinematics.ANGLE_RAD))
    return "; ".join(said)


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


class Checks:
    """Runs checks one after the other and keeps the result of each."""

    def __init__(self, package: str) -> None:
        self.package = package
        self.results: list[dict] = []

    def __call__(self, check_id: str, function, *args) -> object:
        try:
            said = function(*args)
        except Exception as error:  # each failure is a result of its own
            diagnostics = getattr(error, "diagnostics", None) or [{
                "code": "CHECK_FAILED", "severity": "error",
                "message": str(error) or traceback.format_exc(limit=1)}]
            self.results.append({"id": check_id, "status": "fail", "required": True,
                                 "summary": str(error)[:500], "diagnostics": diagnostics})
            print(f"{self.package}: FAILED {check_id}: {error}", file=sys.stderr)
            return None
        summary = "; ".join(said) if isinstance(said, list) else str(said)
        self.results.append({"id": check_id, "status": "pass", "required": True,
                             "summary": summary, "diagnostics": []})
        print(f"{self.package}: {check_id}: {summary}")
        return said


def write(report: Path | None, package: str, results: list[dict]) -> None:
    if report:
        report.write_text(json.dumps({"package": package, "checks": results}, indent=2) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("package")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--expect", type=Path)
    options = parser.parse_args()
    package = options.package
    expect = json.loads(options.expect.read_text()) if options.expect else None
    checks = Checks(package)
    folder = Path(get_package_share_directory(package), "urdf")
    source, = folder.glob("*.urdf.xacro")
    robot_id = source.name.removesuffix(".urdf.xacro")

    def same_robot() -> str:
        shown = ET.canonicalize(source.with_suffix("").read_text(), strip_text=True)
        assert ET.canonicalize(expand(source, ""), strip_text=True) == shown, \
            "xacro gives another robot than shown"
        return "the xacro file gives the robot that was shown"

    now = checks("xacro", same_robot) and expand(source, "")
    if not now:  # such as a package that the xacro file includes, which is not there
        write(options.report, package, checks.results)
        return 1
    checks("meshes", lambda: f"{check_meshes(ET.fromstring(now))} meshes, all there")
    checks("srdf", lambda: f"{check_srdf(package, ET.fromstring(now))} SRDF files, of this robot")
    if expect:
        checks("urdf_pose", check_expected, package, robot_id, expect)
    rclpy.init()
    links = {link.get("name") for link in ET.fromstring(now).findall("link")}
    for prefix in ("", "left_"):
        def frames(prefix: str = prefix) -> str:
            robot = ET.fromstring(expand(source, prefix))
            named = {link.get("name") for link in robot.findall("link")}
            assert named == {"world"} | {prefix + link for link in links - {"world"}}, named
            check_frames(package, prefix, named)
            return f"{len(named)} links in TF with the prefix {prefix!r}"

        checks(f"tf_frames{'_' + prefix.rstrip('_') if prefix else ''}", frames)
        checks(f"tf_pose{'_' + prefix.rstrip('_') if prefix else ''}", check_pose, package,
               ET.fromstring(now), prefix, expect)
    rclpy.shutdown()
    write(options.report, package, checks.results)
    return 1 if any(r["status"] == "fail" for r in checks.results) else 0


if __name__ == "__main__":
    sys.exit(main())
