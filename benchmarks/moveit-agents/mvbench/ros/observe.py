#!/usr/bin/env python3
# mypy: ignore-errors
"""What a submission does in ROS 2 Jazzy, recorded without judging it (#550).

    python3 observe.py PLAN.json OUT_DIR

Runs inside the evaluator image (ROS 2 Jazzy, MoveIt 2, ros2_control, Xvfb), with the frozen
submission mounted read-only. It never edits the submission: it copies `ws/src` to a fresh
workspace at another path and works there. PLAN says which stages to run and with which
requests; OUT_DIR/observations.json gets what happened. The judge (evaluate.py, outside ROS)
compares that with the ground truth. Imports nothing of RDSA.

Stages: build (colcon, xacro, check_urdf, SRDF, meshes, paths, dependencies), init (launch
with RViz under Xvfb; nodes, TF, joint states, controllers, move_group, planning scene, home
validity, RViz and plugin errors in the log).
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROS = "source /opt/ros/jazzy/setup.bash"
WAIT_S = 150
ABSOLUTE = re.compile(r"(?<![\w.])(/home/|/tmp/|/root/|/Users/|/workspace/|/mnt/|/sessions/|"
                      r"file://)[^\s\"'<>)]*")
PKG_REFS = [re.compile(p) for p in (
    r"get_package_share_directory\(\s*[\"']([\w]+)[\"']",
    r"FindPackageShare\(\s*(?:package\s*=\s*)?[\"']([\w]+)[\"']",
    r"\bpackage\s*=\s*[\"']([\w]+)[\"']",
    r"package_name\s*=\s*[\"']([\w]+)[\"']",
    r"package://([\w]+)/",
    r"\$\(find(?:-pkg-share)?\s+([\w]+)\)")]
PLUGIN = re.compile(r"\b([a-z][a-z0-9_]*/[A-Z]\w*)\b")
PLUGIN_USE = [re.compile(p) for p in (
    r"(?:type|kinematics_solver|moveit_controller_manager)\s*:\s*[\"']?([\w]+/\w+)",
    r"<plugin>\s*([\w]+/\w+)\s*</plugin>")]
TEXT = {".py", ".xml", ".xacro", ".urdf", ".srdf", ".yaml", ".yml", ".rviz", ".launch", ".txt",
        ".cmake", ".json", ".md"}
PLUGIN_ERRORS = ("failed to load", "could not find library", "unable to load plugin",
                 "no kinematics plugins defined", "exception while loading",
                 "could not be instantiated", "does not exist. declared types",
                 "pluginlibfactory", "failed to create")


def sh(cmd: str, ws: Path | None = None, timeout: int = 1800,
       env: dict | None = None) -> tuple[int, str]:
    src = f"{ROS} && source {ws}/install/setup.bash && " if ws else f"{ROS} && "
    p = subprocess.run(["bash", "-c", src + cmd], capture_output=True, text=True, check=False,
                       timeout=timeout, env=env)
    return p.returncode, (p.stdout + p.stderr)[-20000:]


def step(status: str, summary: str = "", **more) -> dict:
    return {"status": status, "summary": summary, **more}


def _share(ws: Path, pkg: str) -> Path | None:
    code, out = sh(f"ros2 pkg prefix {pkg}", ws)
    return Path(out.strip().splitlines()[-1]) / "share" / pkg if code == 0 else None


def _xacro(ws: Path, path: Path, args: dict) -> tuple[int, str]:
    a = " ".join(f"{k}:={v}" for k, v in (args or {}).items())
    return sh(f"xacro {path} {a}", ws, timeout=300)


def _plugin_index() -> dict[str, set[str]]:
    """Plugin lookup name -> the installed packages whose plugin descriptions export it."""
    index: dict[str, set[str]] = {}
    share = Path("/opt/ros/jazzy/share")
    for xml in share.glob("*/**/*.xml"):
        try:
            text = xml.read_text(errors="replace")
        except OSError:
            continue
        if "<library" not in text and "<class" not in text:
            continue
        pkg = xml.relative_to(share).parts[0]
        for m in re.finditer(r"<class\b[^>]*?\bname=\"([\w]+/\w+)\"", text):
            index.setdefault(m.group(1), set()).add(pkg)
        for m in re.finditer(r"<class\b[^>]*?\btype=\"[\w:]+\"[^>]*?\bname=\"([^\"]+)\"",
                             text):
            index.setdefault(m.group(1), set()).add(pkg)
    return index


def _closure(roots: set[str]) -> set[str]:
    """roots and every installed package they depend on, transitively."""
    seen, todo = set(), list(roots)
    share = Path("/opt/ros/jazzy/share")
    while todo:
        pkg = todo.pop()
        if pkg in seen:
            continue
        seen.add(pkg)
        xml = share / pkg / "package.xml"
        if xml.is_file():
            try:
                todo += [d for d in _deps(xml) if d not in seen]
            except ET.ParseError:
                pass
    return seen


def _deps(xml: Path) -> set[str]:
    root = ET.parse(xml).getroot()
    tags = ("depend", "exec_depend", "build_depend", "build_export_depend", "run_depend",
            "test_depend")
    return {e.text.strip() for t in tags for e in root.iter(t) if e.text}


def stage_build(plan: dict, out: Path) -> tuple[dict, Path | None, dict]:
    sub = Path(plan["submission"])
    obs: dict = {}
    manifest = {}
    try:
        manifest = json.loads((sub / "delivery.json").read_text())
        obs["manifest"] = step("pass", "delivery.json read")
    except Exception as e:
        obs["manifest"] = step("fail", f"delivery.json: {e}")
        return obs, None, manifest
    # a fresh workspace at a path the agent never saw
    root = Path(plan.get("work", "/work")) / f"elsewhere-{random.randrange(16**8):08x}"
    ws = root / "ws"
    src = sub / "ws" / "src"
    if not src.is_dir():
        obs["build"] = step("fail", "output/ws/src is missing")
        return obs, None, manifest
    shutil.copytree(src, ws / "src", symlinks=False)
    hits = []
    for p in sorted((ws / "src").rglob("*")):
        if p.is_file() and (p.suffix in TEXT or p.name in ("CMakeLists.txt", "package.xml")):
            for m in ABSOLUTE.finditer(p.read_text(errors="replace")):
                hits.append(f"{p.relative_to(ws / 'src')}: {m.group(0)[:120]}")
        if p.is_symlink():
            hits.append(f"{p.relative_to(ws / 'src')}: symlink")
    obs["paths"] = step("fail" if hits else "pass",
                        f"{len(hits)} absolute paths or links into other folders" if hits
                        else "no absolute paths", hits=hits[:50])
    t0 = time.time()
    code, log = sh(f"cd {ws} && colcon build --parallel-workers 1 --event-handlers "
                   f"console_cohesion+", timeout=3600)
    (out / "build.log").write_text(log)
    obs["build"] = step("pass" if code == 0 else "fail", f"colcon exit {code} in "
                        f"{time.time() - t0:.0f} s", tail=log[-3000:])
    if code != 0:
        return obs, None, manifest
    packages = {}
    for xml in sorted((ws / "src").rglob("package.xml")):
        name = ET.parse(xml).getroot().findtext("name").strip()
        packages[name] = xml.parent
    obs["packages"] = sorted(packages)
    # dependencies: every package a file names must be declared by that file's package
    undeclared, unknown = [], []
    plugins: dict[str, set[str]] | None = None
    # a plugin may come from any package the submission depends on, directly or not
    reachable = _closure(set().union(*(_deps(f / "package.xml") for f in packages.values()))
                         | set(packages)) if packages else set()
    for name, folder in packages.items():
        declared = _deps(folder / "package.xml") | {name}
        for p in folder.rglob("*"):
            if not p.is_file() or p.suffix not in TEXT:
                continue
            text = p.read_text(errors="replace")
            for rx in PKG_REFS:
                for ref in rx.findall(text):
                    if ref not in declared:
                        undeclared.append(f"{name}/{p.relative_to(folder)} names {ref}")
                    if ref not in packages and sh(f"ros2 pkg prefix {ref}", ws)[0] != 0:
                        unknown.append(ref)
            if p.suffix in (".yaml", ".yml", ".xacro", ".urdf", ".xml", ".srdf", ".py"):
                if plugins is None:
                    plugins = _plugin_index()
                for ref in set(PLUGIN.findall(text)):
                    pkgs = plugins.get(ref)
                    if pkgs and not pkgs & reachable:
                        undeclared.append(f"{name}/{p.relative_to(folder)} loads {ref} from "
                                          f"{' or '.join(sorted(pkgs))}")
                for rx in PLUGIN_USE:
                    for ref in rx.findall(text):
                        if ref not in plugins:
                            unknown.append(f"plugin {ref}")
    obs["dependencies"] = step("fail" if undeclared or unknown else "pass",
                               f"{len(set(undeclared))} undeclared, {len(set(unknown))} not "
                               "installed", undeclared=sorted(set(undeclared))[:50],
                               unknown=sorted(set(unknown)))
    # URDF and SRDF as the manifest names them
    for what in ("urdf", "srdf"):
        entry = manifest.get(what) or {}
        share = _share(ws, entry.get("package", "")) if entry.get("package") else None
        path = share / entry.get("path", "") if share else None
        if not path or not path.is_file():
            obs[what] = step("fail", f"{what} not found: {entry}")
            continue
        if path.suffix == ".xacro" or ".xacro" in path.name:
            code, text = _xacro(ws, path, entry.get("xacro_args", {}))
        else:
            code, text = 0, path.read_text()
        if code != 0:
            obs[what] = step("fail", f"xacro failed: {text[-1500:]}")
            continue
        (out / f"robot.{what}").write_text(text)
        obs[what] = step("pass", f"{path.name}: {len(text)} characters")
    if obs.get("urdf", {}).get("status") == "pass":
        code, text = sh(f"check_urdf {out / 'robot.urdf'}", ws, timeout=120)
        obs["check_urdf"] = step("pass" if code == 0 else "fail", text[-1500:])
        meshes, missing = 0, []
        for m in re.finditer(r'filename="([^"]+)"', (out / "robot.urdf").read_text()):
            meshes += 1
            f = m.group(1)
            if f.startswith("package://"):
                pkg, rel = f[len("package://"):].split("/", 1)
                share = _share(ws, pkg)
                if not share or not (share / rel).is_file():
                    missing.append(f)
            else:
                missing.append(f + " (not package://)")
        obs["meshes"] = step("fail" if missing else "pass",
                             f"{meshes} mesh files, {len(missing)} not resolved", missing=missing)
    if plan.get("rviz_config", True):
        entry = manifest.get("rviz_config") or {}
        share = _share(ws, entry.get("package", "")) if entry.get("package") else None
        ok = share is not None and (share / entry.get("path", "")).is_file()
        obs["rviz_config"] = step("pass" if ok else "fail", f"{entry}")
    return obs, ws, manifest


# --- runtime -------------------------------------------------------------------------------

class Launch:
    def __init__(self, ws: Path, manifest: dict, out: Path, name: str, rviz: bool) -> None:
        launch = manifest["launch"]
        args = dict(launch.get("args", {}))
        args["use_rviz"] = "true" if rviz else "false"
        a = " ".join(f"{k}:={v}" for k, v in args.items())
        self.env = dict(os.environ, ROS_DOMAIN_ID=str(random.randrange(1, 200)),
                        RCUTILS_LOGGING_BUFFERED_STREAM="0", PYTHONUNBUFFERED="1")
        cmd = f"ros2 launch {launch['package']} {launch['file']} {a}"
        self.xvfb = None
        if rviz:  # our own X server, without authentication, so that we can take pictures
            display = f":{random.randrange(50, 250)}"
            self.xvfb = subprocess.Popen(["Xvfb", display, "-screen", "0", "1600x1000x24",
                                          "-nolisten", "tcp"], stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, start_new_session=True)
            time.sleep(1.0)
            self.env["DISPLAY"] = display
            os.environ["DISPLAY"] = display
        self.log = out / f"{name}.log"
        self.file = open(self.log, "w")
        self.proc = subprocess.Popen(
            ["bash", "-c", f"{ROS} && source {ws}/install/setup.bash && exec {cmd}"],
            stdout=self.file, stderr=subprocess.STDOUT, env=self.env, start_new_session=True)
        os.environ["ROS_DOMAIN_ID"] = self.env["ROS_DOMAIN_ID"]

    def text(self) -> str:
        if not self.file.closed:
            self.file.flush()
        return self.log.read_text(errors="replace")

    def stop(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGINT)
            self.proc.wait(timeout=20)
        except Exception:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except Exception:
                pass
        if self.xvfb:
            self.xvfb.kill()
        self.file.close()


def _params(node, target: str, prefixes: list[str]) -> dict:
    import rclpy
    from rcl_interfaces.srv import GetParameters, ListParameters
    lc = node.create_client(ListParameters, f"{target}/list_parameters")
    gc = node.create_client(GetParameters, f"{target}/get_parameters")
    if not (lc.wait_for_service(timeout_sec=10) and gc.wait_for_service(timeout_sec=10)):
        return {}
    names: list[str] = []
    for prefix in prefixes:  # one at a time: several prefixes at once returned nothing
        req = ListParameters.Request()
        req.prefixes = [prefix]
        req.depth = 0
        fut = lc.call_async(req)
        rclpy.spin_until_future_complete(node, fut, timeout_sec=10)
        names += list(fut.result().result.names) if fut.result() else []
    out = {}
    for i in range(len(names)):  # one at a time: one bad name empties a batch's answer
        greq = GetParameters.Request()
        greq.names = names[i:i + 1]
        fut = gc.call_async(greq)
        rclpy.spin_until_future_complete(node, fut, timeout_sec=10)
        res = fut.result()
        for n, v in zip(greq.names, res.values if res else [], strict=False):
            out[n] = {1: v.bool_value, 2: v.integer_value, 3: v.double_value,
                      4: v.string_value}.get(v.type, None)
    return out


def stage_init(plan: dict, ws: Path, manifest: dict, out: Path) -> dict:
    import rclpy
    from rclpy.node import Node
    from sensor_msgs.msg import JointState

    obs: dict = {}
    launch = Launch(ws, manifest, out, "init", rviz=True)
    rclpy.init()
    node = Node("mvbench_observer")
    try:
        from controller_manager_msgs.srv import ListControllers
        from moveit_msgs.srv import GetPlanningScene, GetStateValidity
        t0 = time.time()
        clients = {"scene": node.create_client(GetPlanningScene, "/get_planning_scene"),
                   "valid": node.create_client(GetStateValidity, "/check_state_validity"),
                   "controllers": node.create_client(ListControllers,
                                                     "/controller_manager/list_controllers")}
        ready = False
        while time.time() - t0 < WAIT_S:
            rclpy.spin_once(node, timeout_sec=0.5)
            if all(c.service_is_ready() for c in clients.values()) and \
                    "You can start planning now" in launch.text():
                ready = True
                break
            if launch.proc.poll() is not None:
                break
        obs["move_group"] = step("pass" if ready else "fail",
                                 f"ready after {time.time() - t0:.0f} s" if ready else
                                 "move_group, its services or the controller manager did not "
                                 f"come up in {WAIT_S} s")
        time.sleep(3.0)
        names = {n for n, _ns in node.get_node_names_and_namespaces()}
        obs["nodes"] = sorted(names)
        # joint states
        seen: dict = {}

        def on_js(msg):
            seen.update({n: p for n, p in zip(msg.name, msg.position, strict=False)})
        sub = node.create_subscription(JointState, "/joint_states", on_js, 10)
        t1 = time.time()
        while time.time() - t1 < 5:
            rclpy.spin_once(node, timeout_sec=0.2)
        node.destroy_subscription(sub)
        obs["joint_states"] = {k: float(v) for k, v in seen.items()}
        # TF: every link of the URDF from the planning frame
        import tf2_ros
        buf = tf2_ros.Buffer()
        listener = tf2_ros.TransformListener(buf, node)  # noqa: F841
        t1 = time.time()
        while time.time() - t1 < 4:
            rclpy.spin_once(node, timeout_sec=0.2)
        frame = manifest.get("planning", {}).get("planning_frame", "world")
        links = []
        urdf = out / "robot.urdf"
        if urdf.is_file():
            links = [e.get("name") for e in ET.parse(urdf).getroot().findall("link")]
        tf, missing = {}, []
        for link in links:
            try:
                t = buf.lookup_transform(frame, link, rclpy.time.Time())
                tr, ro = t.transform.translation, t.transform.rotation
                tf[link] = {"xyz": [tr.x, tr.y, tr.z], "quat": [ro.x, ro.y, ro.z, ro.w]}
            except Exception:
                missing.append(link)
        obs["tf"] = {"frame": frame, "poses": tf, "missing": missing}
        # controllers
        if clients["controllers"].service_is_ready():
            fut = clients["controllers"].call_async(ListControllers.Request())
            rclpy.spin_until_future_complete(node, fut, timeout_sec=10)
            res = fut.result()
            obs["controllers"] = {c.name: {"state": c.state, "type": c.type,
                                           "claimed": list(c.claimed_interfaces)}
                                  for c in (res.controller if res else [])}
        # planning scene
        if clients["scene"].service_is_ready():
            fut = clients["scene"].call_async(GetPlanningScene.Request())
            rclpy.spin_until_future_complete(node, fut, timeout_sec=10)
            res = fut.result()
            acm = list(res.scene.allowed_collision_matrix.entry_names) if res else []
            obs["planning_scene"] = {"ok": res is not None,
                                     "robot": res.scene.robot_model_name if res else None,
                                     "acm_entries": acm}
        # home validity: the state given in the plan, for the arm group
        home = plan.get("home")
        if home and clients["valid"].service_is_ready():
            req = GetStateValidity.Request()
            req.robot_state.joint_state.name = list(home)
            req.robot_state.joint_state.position = [float(v) for v in home.values()]
            req.group_name = ""  # the whole robot: an arm group alone skips gripper contacts
            fut = clients["valid"].call_async(req)
            rclpy.spin_until_future_complete(node, fut, timeout_sec=10)
            res = fut.result()
            obs["home_valid"] = {"valid": bool(res.valid) if res else None,
                                 "contacts": [[c.contact_body_1, c.contact_body_2]
                                              for c in (res.contacts if res else [])]}
        # move_group's parameters: joint limits and kinematics solvers, asked over its services
        obs["params"] = _params(node, "/move_group", ["robot_description_planning",
                                                      "robot_description_kinematics"])
        if plan.get("screenshot"):
            time.sleep(8)
            subprocess.run(["import", "-window", "root", str(out / "init.png")], check=False,
                           capture_output=True, timeout=30, env=launch.env)
        obs["rviz_alive"] = any(n == "rviz" or n.startswith("rviz_")
                                for n, _ns in node.get_node_names_and_namespaces())
        if plan.get("scenarios") and ready:
            import probe  # beside this file
            t1 = time.time()
            try:
                obs["probe"] = probe.run(node, plan["scenarios"], manifest,
                                         lambda m: print(f"probe: {m}", flush=True))
            except Exception as e:
                import traceback
                obs["probe"] = {"observer_error": f"{e}",
                                "trace": traceback.format_exc()[-3000:]}
            obs["probe_seconds"] = round(time.time() - t1, 1)
            if plan.get("screenshot"):  # the workcell in the scene
                subprocess.run(["import", "-window", "root", str(out / "scene.png")],
                               check=False, capture_output=True, timeout=30, env=launch.env)
        if plan.get("execute") and ready:
            import execute  # beside this file
            t1 = time.time()
            try:
                obs["execute"] = execute.run(node, plan, manifest,
                                             lambda m: print(f"execute: {m}", flush=True))
            except Exception as e:
                import traceback
                obs["execute"] = {"observer_error": f"{e}",
                                  "trace": traceback.format_exc()[-3000:]}
            obs["execute_seconds"] = round(time.time() - t1, 1)
            if plan.get("screenshot"):  # the part where it was placed
                subprocess.run(["import", "-window", "root", str(out / "placed.png")],
                               check=False, capture_output=True, timeout=30, env=launch.env)
    finally:
        node.destroy_node()
        rclpy.shutdown()
        launch.stop()
    # what happened before we stopped it: shutdown noise is not the submission's
    text = launch.text().split("user interrupted with ctrl-c")[0]
    lines = [ln for ln in text.splitlines() if any(p in ln.lower() for p in PLUGIN_ERRORS)]
    rviz = [ln for ln in text.splitlines() if "rviz" in ln.lower() and
            ("[error]" in ln.lower() or "[fatal]" in ln.lower() or "process has died" in ln)
            and "/recognize_objects not available" not in ln]  # MoveIt's plugin always says it
    obs["plugin_errors"] = lines[:40]
    obs["rviz_errors"] = rviz[:40]
    obs["rviz_started"] = "rviz2" in text
    obs["log_tail"] = text[-4000:]
    return obs


def main() -> int:
    plan = json.loads(Path(sys.argv[1]).read_text())
    out = Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    result: dict = {"schema": "mvbench-observations-1", "stages": plan.get("stages", [])}
    build, ws, manifest = stage_build(plan, out)
    result["build"] = build
    if ws and "init" in plan.get("stages", []) and manifest.get("launch"):
        try:
            result["init"] = stage_init(plan, ws, manifest, out)
        except Exception as e:
            import traceback
            result["init"] = {"observer_error": f"{e}", "trace": traceback.format_exc()[-3000:]}
    (out / "observations.json").write_text(json.dumps(result, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
