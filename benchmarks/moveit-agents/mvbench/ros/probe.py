"""Scenario probes for gates 4-6, run inside the evaluator image against a running move_group.

Records only: MoveIt's forward kinematics, inverse kinematics, state validity and plans for the
hidden scenarios. The host-side judge decides. World objects are the workcell and, per task,
one extra obstacle; the evaluator places them itself through /apply_planning_scene.
"""
from __future__ import annotations

import math
import time

PLAN_TIME_S = 5.0
PLAN_TRIES = 3
PLAN_ATTEMPTS = 3


def _call(node, client, req, timeout: float = 15.0):
    import rclpy
    fut = client.call_async(req)
    rclpy.spin_until_future_complete(node, fut, timeout_sec=timeout)
    return fut.result()


def _state(q: dict[str, float]):
    from moveit_msgs.msg import RobotState
    s = RobotState()
    s.joint_state.name = list(q)
    s.joint_state.position = [float(v) for v in q.values()]
    return s


def _pose_stamped(p: dict, frame: str):
    from geometry_msgs.msg import PoseStamped
    ps = PoseStamped()
    ps.header.frame_id = frame
    ps.pose.position.x, ps.pose.position.y, ps.pose.position.z = p["xyz"]
    q = p["quat"]
    ps.pose.orientation.x, ps.pose.orientation.y = q[0], q[1]
    ps.pose.orientation.z, ps.pose.orientation.w = q[2], q[3]
    return ps


def _rpy_quat(r: float, p: float, y: float) -> list[float]:
    cr, sr = math.cos(r / 2), math.sin(r / 2)
    cp, sp = math.cos(p / 2), math.sin(p / 2)
    cy, sy = math.cos(y / 2), math.sin(y / 2)
    return [sr * cp * cy - cr * sp * sy, cr * sp * cy + sr * cp * sy,
            cr * cp * sy - sr * sp * cy, cr * cp * cy + sr * sp * sy]


def _box_object(box: dict, frame: str, remove: bool = False):
    from geometry_msgs.msg import Pose
    from moveit_msgs.msg import CollisionObject
    from shape_msgs.msg import SolidPrimitive
    o = CollisionObject()
    o.header.frame_id = frame
    o.id = box["name"]
    if remove:
        o.operation = CollisionObject.REMOVE
        return o
    prim = SolidPrimitive()
    prim.type = SolidPrimitive.BOX
    prim.dimensions = [float(v) for v in box["size_m"]]
    pose = Pose()
    pose.position.x, pose.position.y, pose.position.z = [float(v) for v in box["xyz_m"]]
    q = _rpy_quat(*box["rpy_rad"])
    pose.orientation.x, pose.orientation.y, pose.orientation.z, pose.orientation.w = q
    o.primitives = [prim]
    o.primitive_poses = [pose]
    o.operation = CollisionObject.ADD
    return o


def _apply(node, client, objects: list) -> bool:
    from moveit_msgs.msg import PlanningScene
    from moveit_msgs.srv import ApplyPlanningScene
    req = ApplyPlanningScene.Request()
    scene = PlanningScene()
    scene.is_diff = True
    scene.world.collision_objects = objects
    req.scene = scene
    res = _call(node, client, req)
    return bool(res and res.success)


def run(node, scen: dict, manifest: dict, log) -> dict:
    """Probe move_group with every scenario; returns what MoveIt answered."""
    import rclpy
    from moveit_msgs.action import MoveGroup
    from moveit_msgs.msg import (
        Constraints,
        JointConstraint,
        OrientationConstraint,
        PositionConstraint,
    )
    from moveit_msgs.srv import ApplyPlanningScene, GetPositionFK, GetPositionIK, GetStateValidity
    from rclpy.action import ActionClient
    from shape_msgs.msg import SolidPrimitive

    planning = manifest.get("planning", {})
    group = planning.get("arm_group", "")
    frame = planning.get("planning_frame", "world")
    tcp = planning.get("tcp_link", "tcp")
    flange = planning.get("flange_link", "flange")
    fk_c = node.create_client(GetPositionFK, "/compute_fk")
    ik_c = node.create_client(GetPositionIK, "/compute_ik")
    val_c = node.create_client(GetStateValidity, "/check_state_validity")
    scene_c = node.create_client(ApplyPlanningScene, "/apply_planning_scene")
    act = ActionClient(node, MoveGroup, "/move_action")
    out: dict = {"group": group, "frame": frame}
    for name, c in (("compute_fk", fk_c), ("compute_ik", ik_c), ("check_state_validity", val_c),
                    ("apply_planning_scene", scene_c)):
        if not c.wait_for_service(timeout_sec=10):
            out.setdefault("missing_services", []).append(name)
    home = scen["home"]

    # gate 4: forward kinematics
    t0 = time.time()
    fk = []
    for q in scen["fk"]:
        req = GetPositionFK.Request()
        req.header.frame_id = frame
        req.fk_link_names = [tcp, flange]
        req.robot_state = _state({**home, **q})
        res = _call(node, fk_c, req) if fk_c.service_is_ready() else None
        poses = {}
        if res is not None and res.error_code.val == 1:
            for n, ps in zip(res.fk_link_names, res.pose_stamped, strict=False):
                p, o = ps.pose.position, ps.pose.orientation
                poses[n] = {"xyz": [p.x, p.y, p.z], "quat": [o.x, o.y, o.z, o.w],
                            "frame": ps.header.frame_id}
        fk.append({"code": res.error_code.val if res else None, "poses": poses})
    out["fk"] = fk
    log(f"fk {len(fk)} in {time.time() - t0:.0f} s")

    # gate 4: inverse kinematics, seeded at home, collisions ignored (gate 5 covers them)
    t0 = time.time()
    ik = []
    for item in scen["ik"]:
        req = GetPositionIK.Request()
        req.ik_request.group_name = group
        req.ik_request.robot_state = _state(home)
        req.ik_request.avoid_collisions = False
        req.ik_request.ik_link_name = tcp
        req.ik_request.pose_stamped = _pose_stamped(item["pose"], frame)
        req.ik_request.timeout.sec = 1
        res = _call(node, ik_c, req) if ik_c.service_is_ready() else None
        sol = {}
        if res is not None and res.error_code.val == 1:
            js = res.solution.joint_state
            sol = {n: float(p) for n, p in zip(js.name, js.position, strict=False)}
        ik.append({"code": res.error_code.val if res else None, "solution": sol})
    out["ik"] = ik
    log(f"ik {len(ik)} in {time.time() - t0:.0f} s")

    # gate 5: the workcell in the scene, then every control state for the whole robot
    out["world_applied"] = _apply(node, scene_c, [_box_object(b, frame) for b in scen["world"]]) \
        if scene_c.service_is_ready() else False
    time.sleep(1.0)
    controls = []
    for c in scen["controls"]:
        if c.get("obstacle"):
            _apply(node, scene_c, [_box_object(c["obstacle"], frame)])
        req = GetStateValidity.Request()
        req.robot_state = _state({**home, **c["q"]})
        req.group_name = ""
        res = _call(node, val_c, req) if val_c.service_is_ready() else None
        if c.get("obstacle"):
            _apply(node, scene_c, [_box_object(c["obstacle"], frame, remove=True)])
        controls.append({"valid": bool(res.valid) if res else None,
                         "contacts": sorted({f"{x.contact_body_1}|{x.contact_body_2}"
                                             for x in (res.contacts if res else [])})})
    out["controls"] = controls

    # gate 6: plans only (gate 7 executes)
    plans = []
    ready = act.wait_for_server(timeout_sec=10)
    for task in scen["plans"]:
        rec: dict = {"id": task["id"]}
        if not ready:
            rec["error"] = "no /move_action server"
            plans.append(rec)
            continue
        extra = task.get("obstacle")
        if extra:
            rec["obstacle_applied"] = _apply(node, scene_c, [_box_object(extra, frame)])
        goal = MoveGroup.Goal()
        r = goal.request
        r.group_name = group
        r.num_planning_attempts = PLAN_ATTEMPTS
        r.allowed_planning_time = PLAN_TIME_S
        r.max_velocity_scaling_factor = 0.5
        r.max_acceleration_scaling_factor = 0.5
        r.start_state = _state({**home, **task["start"]})
        cons = Constraints()
        if task["kind"] == "joint":
            for n in scen["moving_joints"]:
                jc = JointConstraint()
                jc.joint_name = n
                jc.position = float(task["goal"][n])
                jc.tolerance_above = jc.tolerance_below = 1e-3
                jc.weight = 1.0
                cons.joint_constraints.append(jc)
        else:
            ps = _pose_stamped(task["pose"], frame)
            pc = PositionConstraint()
            pc.header.frame_id = frame
            pc.link_name = tcp
            sphere = SolidPrimitive()
            sphere.type = SolidPrimitive.SPHERE
            sphere.dimensions = [1e-3]
            pc.constraint_region.primitives = [sphere]
            pc.constraint_region.primitive_poses = [ps.pose]
            pc.weight = 1.0
            oc = OrientationConstraint()
            oc.header.frame_id = frame
            oc.link_name = tcp
            oc.orientation = ps.pose.orientation
            oc.absolute_x_axis_tolerance = oc.absolute_y_axis_tolerance = \
                oc.absolute_z_axis_tolerance = 1e-2
            oc.weight = 1.0
            cons.position_constraints = [pc]
            cons.orientation_constraints = [oc]
        r.goal_constraints = [cons]
        goal.planning_options.plan_only = True
        t0 = time.time()
        # OMPL and IK sampling are random: a goal that must succeed gets PLAN_TRIES requests,
        # one that must fail gets one, so a retry can only help a correct robot
        tries = PLAN_TRIES if task.get("must_succeed", True) else 1
        for n_try in range(1, tries + 1):
            rec["tries"] = n_try
            send = act.send_goal_async(goal)
            rclpy.spin_until_future_complete(node, send, timeout_sec=10)
            handle = send.result()
            if handle is None or not handle.accepted:
                rec["error"] = "goal not accepted"
                break
            fut = handle.get_result_async()
            rclpy.spin_until_future_complete(node, fut, timeout_sec=PLAN_TIME_S * 3 + 20)
            res = fut.result()
            if res is None:
                rec["error"] = "no result in time"
                continue
            rec.pop("error", None)
            result = res.result
            jt = result.planned_trajectory.joint_trajectory
            rec["code"] = result.error_code.val
            rec["planning_time"] = result.planning_time
            rec["joint_names"] = list(jt.joint_names)
            rec["points"] = [[float(v) for v in p.positions] for p in jt.points]
            rec["times"] = [p.time_from_start.sec + p.time_from_start.nanosec * 1e-9
                            for p in jt.points]
            if rec["code"] == 1:
                break
        rec["wall_s"] = round(time.time() - t0, 2)
        if extra:
            _apply(node, scene_c, [_box_object(extra, frame, remove=True)])
        plans.append(rec)
    out["plans"] = plans
    log(f"plans {len(plans)}")
    return out
