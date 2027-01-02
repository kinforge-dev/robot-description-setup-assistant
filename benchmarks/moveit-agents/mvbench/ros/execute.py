"""Execution probes for gates 7 and 8, run inside the evaluator image on mock hardware.

Records only. Gate 7 moves the arm to joint goals and back (one goal twice), and the gripper to
its open and closed states, and reads /joint_states after each move. Gate 8 runs the 13-step
pick and place that the host planned in world coordinates. The judge decides from the joint
states with the ground truth's kinematics, not from MoveIt's model.
"""
from __future__ import annotations

import time

from probe import PLAN_ATTEMPTS, PLAN_TIME_S, _box_object, _call, _pose_stamped

SETTLE_S = 1.0
TRIES = 5  # requests per free-space move; each is PLAN_ATTEMPTS parallel attempts of PLAN_TIME_S


class Runner:
    def __init__(self, node, manifest: dict, log) -> None:
        from moveit_msgs.action import ExecuteTrajectory, MoveGroup
        from moveit_msgs.srv import ApplyPlanningScene, GetCartesianPath, GetPlanningScene
        from rclpy.action import ActionClient
        from sensor_msgs.msg import JointState

        self.node = node
        self.log = log
        p = manifest.get("planning", {})
        self.arm = p.get("arm_group", "")
        self.gripper = p.get("gripper_group", "")
        self.frame = p.get("planning_frame", "world")
        self.tcp = p.get("tcp_link", "tcp")
        self.move = ActionClient(node, MoveGroup, "/move_action")
        self.exec = ActionClient(node, ExecuteTrajectory, "/execute_trajectory")
        self.cart = node.create_client(GetCartesianPath, "/compute_cartesian_path")
        self.scene = node.create_client(ApplyPlanningScene, "/apply_planning_scene")
        self.get_scene = node.create_client(GetPlanningScene, "/get_planning_scene")
        self.js: dict[str, float] = {}

        def on_js(msg):
            self.js.update({n: float(v) for n, v in zip(msg.name, msg.position, strict=False)})
        self.sub = node.create_subscription(JointState, "/joint_states", on_js, 10)
        self.ready = self.move.wait_for_server(timeout_sec=10) and \
            self.exec.wait_for_server(timeout_sec=10)

    def spin(self, seconds: float) -> None:
        import rclpy
        t0 = time.time()
        while time.time() - t0 < seconds:
            rclpy.spin_once(self.node, timeout_sec=0.05)

    def joints(self) -> dict[str, float]:
        self.spin(SETTLE_S)
        return dict(self.js)

    def _send(self, client, goal, timeout: float) -> tuple[int | None, str]:
        import rclpy
        send = client.send_goal_async(goal)
        rclpy.spin_until_future_complete(self.node, send, timeout_sec=10)
        handle = send.result()
        if handle is None or not handle.accepted:
            return None, "goal not accepted"
        fut = handle.get_result_async()
        rclpy.spin_until_future_complete(self.node, fut, timeout_sec=timeout)
        res = fut.result()
        if res is None:
            return None, "no result in time"
        return res.result.error_code.val, ""

    def move_to(self, group: str, joints: dict[str, float] | None = None,
                pose: dict | None = None) -> dict:
        from moveit_msgs.action import MoveGroup
        from moveit_msgs.msg import (
            Constraints,
            JointConstraint,
            OrientationConstraint,
            PositionConstraint,
        )
        from shape_msgs.msg import SolidPrimitive
        goal = MoveGroup.Goal()
        r = goal.request
        r.group_name = group
        r.num_planning_attempts = PLAN_ATTEMPTS
        r.allowed_planning_time = PLAN_TIME_S
        r.max_velocity_scaling_factor = 0.5
        r.max_acceleration_scaling_factor = 0.5
        r.start_state.is_diff = True
        cons = Constraints()
        for n, v in (joints or {}).items():
            jc = JointConstraint()
            jc.joint_name = n
            jc.position = float(v)
            jc.tolerance_above = jc.tolerance_below = 1e-4
            jc.weight = 1.0
            cons.joint_constraints.append(jc)
        if pose is not None:
            ps = _pose_stamped(pose, self.frame)
            pc = PositionConstraint()
            pc.header.frame_id = self.frame
            pc.link_name = self.tcp
            sphere = SolidPrimitive()
            sphere.type = SolidPrimitive.SPHERE
            sphere.dimensions = [1e-3]
            pc.constraint_region.primitives = [sphere]
            pc.constraint_region.primitive_poses = [ps.pose]
            pc.weight = 1.0
            oc = OrientationConstraint()
            oc.header.frame_id = self.frame
            oc.link_name = self.tcp
            oc.orientation = ps.pose.orientation
            oc.absolute_x_axis_tolerance = oc.absolute_y_axis_tolerance = \
                oc.absolute_z_axis_tolerance = 1e-2
            oc.weight = 1.0
            cons.position_constraints = [pc]
            cons.orientation_constraints = [oc]
        r.goal_constraints = [cons]
        goal.planning_options.plan_only = False
        t0 = time.time()
        tries, code, err = 0, None, ""
        while tries < TRIES and code != 1:  # OMPL is random: a failed request is asked again
            tries += 1
            code, err = self._send(self.move, goal, PLAN_TIME_S * 3 + 60)
        return {"code": code, "error": err, "seconds": round(time.time() - t0, 2),
                "tries": tries, "joints": self.joints()}

    def straight(self, pose: dict) -> dict:
        """A straight TCP line from where the arm is to pose, then executed."""
        from moveit_msgs.action import ExecuteTrajectory
        from moveit_msgs.srv import GetCartesianPath
        req = GetCartesianPath.Request()
        req.header.frame_id = self.frame
        req.start_state.is_diff = True
        req.group_name = self.arm
        req.link_name = self.tcp
        req.waypoints = [_pose_stamped(pose, self.frame).pose]
        req.max_step = 0.005
        req.jump_threshold = 0.0
        req.avoid_collisions = True
        res = _call(self.node, self.cart, req) if self.cart.service_is_ready() else None
        if res is None:
            return {"code": None, "error": "no answer from /compute_cartesian_path",
                    "joints": self.joints()}
        rec = {"fraction": float(res.fraction), "cartesian_code": res.error_code.val}
        if res.fraction < 0.999:
            rec.update(code=None, error=f"only {res.fraction:.3f} of the line is possible",
                       joints=self.joints())
            return rec
        goal = ExecuteTrajectory.Goal()
        goal.trajectory = res.solution
        t0 = time.time()
        code, err = self._send(self.exec, goal, 60)
        rec.update(code=code, error=err, seconds=round(time.time() - t0, 2),
                   joints=self.joints())
        return rec

    def apply(self, objects=(), attached=()) -> bool:
        from moveit_msgs.msg import PlanningScene
        from moveit_msgs.srv import ApplyPlanningScene
        req = ApplyPlanningScene.Request()
        scene = PlanningScene()
        scene.is_diff = True
        scene.robot_state.is_diff = True
        scene.world.collision_objects = list(objects)
        scene.robot_state.attached_collision_objects = list(attached)
        req.scene = scene
        res = _call(self.node, self.scene, req)
        self.spin(0.3)
        return bool(res and res.success)

    def attach(self, part: dict, link: str, touch: list[str]) -> bool:
        from moveit_msgs.msg import AttachedCollisionObject, CollisionObject
        a = AttachedCollisionObject()
        a.link_name = link
        a.object.id = part["name"]
        a.object.header.frame_id = self.frame
        a.object.operation = CollisionObject.ADD  # no shapes: MoveIt moves the world object
        a.touch_links = touch
        return self.apply(attached=[a])

    def detach(self, part: dict, link: str) -> bool:
        from moveit_msgs.msg import AttachedCollisionObject, CollisionObject
        a = AttachedCollisionObject()
        a.link_name = link
        a.object.id = part["name"]
        a.object.operation = CollisionObject.REMOVE
        return self.apply(attached=[a])

    def object_pose(self, name: str) -> dict | None:
        from moveit_msgs.msg import PlanningSceneComponents
        from moveit_msgs.srv import GetPlanningScene
        req = GetPlanningScene.Request()
        req.components.components = PlanningSceneComponents.WORLD_OBJECT_GEOMETRY
        res = _call(self.node, self.get_scene, req)
        for o in (res.scene.world.collision_objects if res else []):
            if o.id == name:
                p, q = o.pose.position, o.pose.orientation
                return {"xyz": [p.x, p.y, p.z], "quat": [q.x, q.y, q.z, q.w]}
        return None


def run(node, plan: dict, manifest: dict, log) -> dict:
    ex = plan["execute"]
    r = Runner(node, manifest, log)
    out: dict = {"ready": r.ready}
    if not r.ready:
        return out
    out["world_applied"] = r.apply(objects=[_box_object(b, r.frame) for b in ex["world"]])
    # gate 7: joint goals, one twice, home between; then the gripper
    moves = []
    for k, goal in enumerate(ex["joint_goals"]):
        rec = r.move_to(r.arm, joints=goal)
        rec["goal"] = k
        moves.append(rec)
        back = r.move_to(r.arm, joints=ex["home"])
        back["goal"] = "home"
        moves.append(back)
    out["moves"] = moves
    grip = {}
    for name in ("open", "closed", "open"):
        target = (manifest.get("gripper") or {}).get(name)
        if not target:
            grip[name] = {"error": "no such state in delivery.json"}
            continue
        grip[name] = r.move_to(r.gripper, joints=target)
    out["gripper"] = grip
    log("execution moves done")
    # gate 8: pick and place
    pp = ex["pick_place"]
    part = pp["part"]
    steps = []

    def step(name: str, rec: dict) -> bool:
        rec["step"] = name
        steps.append(rec)
        ok = rec.get("code") == 1 or rec.get("ok") is True
        log(f"pick and place {len(steps)} {name}: {'ok' if ok else rec}")
        return ok

    open_state = (manifest.get("gripper") or {}).get("open") or {}
    link = pp["attach_link"]
    touch = pp["touch_links"]
    plan_steps = [
        ("add part", lambda: {"ok": r.apply(objects=[_box_object(part, r.frame)])}),
        ("open gripper", lambda: r.move_to(r.gripper, joints=open_state)),
        ("move above the part", lambda: r.move_to(r.arm, pose=pp["pre_grasp"])),
        ("approach", lambda: r.straight(pp["grasp"])),
        ("attach part", lambda: {"ok": r.attach(part, link, touch), "joints": r.joints()}),
        ("close on the part", lambda: r.move_to(r.gripper, joints=pp["grip"])),
        ("lift", lambda: r.straight(pp["lifted"])),
        ("move above the place", lambda: r.move_to(r.arm, pose=pp["pre_place"])),
        ("descend", lambda: r.straight(pp["place"])),
        ("open gripper", lambda: r.move_to(r.gripper, joints=open_state)),
        ("detach part", lambda: {"ok": r.detach(part, link),
                                 "part_pose": r.object_pose(part["name"]),
                                 "joints": r.joints()}),
        ("retreat", lambda: r.straight(pp["retreat"])),
        ("return home", lambda: r.move_to(r.arm, joints=ex["home"])),
    ]
    for name, fn in plan_steps:
        try:
            ok = step(name, fn())
        except Exception as e:  # recorded: an observer fault is not the submission's
            ok = step(name, {"error": f"observer: {e}"})
        if not ok:
            break
    out["pick_place"] = steps
    return out
