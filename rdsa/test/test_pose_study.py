"""Pose studies (#327) on a small analytic arm, two bases and one obstacle.

The arm: joint 1 about z at 0.3 m, joints 2 and 3 about y with links of 0.5 m and 0.4 m, a wrist
of joints 4 (z), 5 (y), 6 (z) 0.1 m apart. With the wrist at zero the flange is, by hand,

    r = 0.5 sin(q2) + 0.6 sin(q2 + q3),  z = 0.3 + 0.5 cos(q2) + 0.6 cos(q2 + q3),
    x = r cos(q1),  y = r sin(q1),  R = Rz(q1) Ry(q2 + q3),

which gives the targets below without the code under test. No point is reachable beyond
0.5 + 0.4 + 0.1 + 0.1 = 1.1 m from joint 2.
"""
from __future__ import annotations

import math

from rdsa.applications.pick_place import PickPlaceTask
from rdsa.applications.pose_study import Box, SegmentBoxes, Settings, chain_of, study

LIMIT = 'lower="-3.0" upper="3.0" effort="1" velocity="1"'


def joint(name, parent, child, xyz, axis):
    return (f'<joint name="{name}" type="revolute"><parent link="{parent}"/>'
            f'<child link="{child}"/><origin xyz="{xyz}" rpy="0 0 0"/>'
            f'<axis xyz="{axis}"/><limit {LIMIT}/></joint>')


ARM = "<robot name='analytic'>" + "".join(f"<link name='{n}'/>" for n in (
    "base_link", "l1", "l2", "l3", "l4", "l5", "flange")) + "".join((
        joint("j1", "base_link", "l1", "0 0 0.3", "0 0 1"),
        joint("j2", "l1", "l2", "0 0 0", "0 1 0"),
        joint("j3", "l2", "l3", "0 0 0.5", "0 1 0"),
        joint("j4", "l3", "l4", "0 0 0.4", "0 0 1"),
        joint("j5", "l4", "l5", "0 0 0.1", "0 1 0"),
        joint("j6", "l5", "flange", "0 0 0.1", "0 0 1"))) + "</robot>"


def analytic(q1, q2, q3):
    r = 0.5 * math.sin(q2) + 0.6 * math.sin(q2 + q3)
    z = 0.3 + 0.5 * math.cos(q2) + 0.6 * math.cos(q2 + q3)
    return [r * math.cos(q1), r * math.sin(q1), z], [0.0, q2 + q3, q1]  # rpy: yaw q1, pitch


def waypoint(id, kind, q, base=(0.0, 0.0)):
    xyz, rpy = analytic(*q)
    return {"id": id, "kind": kind, "frame": "tcp",
            "pose": {"xyz": [xyz[0] + base[0], xyz[1] + base[1], xyz[2]], "rpy": rpy},
            "tolerance": {"position": 1e-4, "orientation": 1e-3}}


TASK = {
    "units": {"length": "m", "angle": "rad"},
    "workpiece": {"mass_kg": 5},
    "tool": {"mass_kg": 1, "tcp": {"xyz": [0, 0, 0], "rpy": [0, 0, 0]}},
    "bases": [{"id": "floor", "pose": {"xyz": [0, 0, 0], "rpy": [0, 0, 0]}},
              {"id": "pedestal", "pose": {"xyz": [0, 0, 0.2], "rpy": [0, 0, 0]}}],
    "waypoints": [waypoint("approach", "approach", (0.8, 0.6, 0.9)),
                  waypoint("pick", "pick", (-0.8, 0.7, 0.8)),
                  {"id": "far", "kind": "place", "frame": "tcp",
                   "pose": {"xyz": [2.0, 0, 0.3], "rpy": [0, 1.5, 0]}}],
}
FAST = Settings(seeds=6, max_iterations=150, time_budget_s=30)


def run(task=TASK, **kw):
    return study(PickPlaceTask.model_validate(task), "analytic", ARM, "base_link", "flange",
                 settings=kw.pop("settings", FAST), **kw)


def by(result, base, waypoint):
    return next(s for s in result.samples if s.base == base and s.waypoint == waypoint)


def test_the_chain_is_read_with_its_limits():
    chain = chain_of(ARM, "base_link", "flange")
    assert [j.name for j in chain.movable] == ["j1", "j2", "j3", "j4", "j5", "j6"]
    assert chain.movable[0].lower == -3.0


def test_reachable_poses_are_solved_and_checked_by_independent_fk():
    result = run()
    for name in ("approach", "pick"):
        s = by(result, "floor", name)
        assert s.status == "feasible", s.reason
        assert s.fk_position_residual_m < 1e-4 and s.fk_orientation_residual_rad < 1e-3
        assert s.collision == "unknown"  # no backend: never "clear"
    # Against the analytic coordinates, not the solver's own FK.
    from rdsa.export.kinematics import joints_of, link_pose
    s = by(result, "floor", "pick")
    pose = link_pose(joints_of(ARM), "flange", dict(zip(
        ["j1", "j2", "j3", "j4", "j5", "j6"], s.q, strict=True)))
    assert math.dist(pose.xyz, analytic(-0.8, 0.7, 0.8)[0]) < 1e-4


def test_an_out_of_bounds_point_is_excluded_not_attempted():
    s = by(run(), "floor", "far")
    assert s.status == "excluded" and s.q is None
    assert "1.1000 m" in s.reason


def test_a_timed_out_solver_is_unresolved_not_impossible():
    ticks = iter(range(0, 10**6, 100))
    result = run(clock=lambda: float(next(ticks)))
    s = by(result, "floor", "approach")
    assert s.status == "unresolved"
    assert "budget" in s.reason


def test_a_missing_backend_leaves_collisions_and_the_cycle_unknown():
    task = {**TASK, "waypoints": TASK["waypoints"][:2]}
    result = run(task)
    floor = next(c for c in result.coverage if c.base == "floor")
    assert (floor.feasible, floor.total) == (2, 2)
    assert floor.cycle == "unknown"
    assert all(t.status == "unknown" for t in result.transitions if t.base == "floor")
    assert result.collision_backend is None


def test_reachable_endpoints_with_a_blocked_approach_are_not_a_feasible_cycle():
    task = {**TASK, "waypoints": TASK["waypoints"][:2]}
    wall = Box(id="post", min_xyz=(0.3, -0.06, 0.0), max_xyz=(0.9, 0.06, 1.5))
    result = run(task, collision=SegmentBoxes([wall], radius_m=0.04))
    floor = next(c for c in result.coverage if c.base == "floor")
    assert by(result, "floor", "approach").status == "feasible"
    assert by(result, "floor", "pick").status == "feasible"
    move = next(t for t in result.transitions if t.base == "floor")
    assert move.status == "fail" and move.contacts == ("post",)
    assert 0 < move.blocked_at < 1
    assert floor.cycle == "fail"
    assert floor.path_planning == "not_run"  # never extrapolated from the endpoints


def test_a_clear_cell_gives_a_sampled_feasible_cycle():
    task = {**TASK, "waypoints": TASK["waypoints"][:2]}
    far_away = Box(id="fence", min_xyz=(3, 3, 0), max_xyz=(4, 4, 2))
    result = run(task, collision=SegmentBoxes([far_away], radius_m=0.04))
    assert next(c for c in result.coverage if c.base == "floor").cycle == "pass"


def test_a_replay_reproduces_the_witnesses():
    a, b = run(), run()
    for x, y in zip(a.samples, b.samples, strict=True):
        assert x.key == y.key and x.status == y.status
        if x.q:
            assert max(abs(u - v) for u, v in zip(x.q, y.q, strict=True)) < 1e-9


def test_a_15_mm_spacer_refreshes_only_the_affected_base():
    first = run()
    spacer = {**TASK, "bases": [TASK["bases"][0],
                                {"id": "pedestal", "pose": {"xyz": [0, 0, 0.215],
                                                            "rpy": [0, 0, 0]}}]}
    second = run(spacer, previous=first)
    assert second.reused == 3  # the floor's samples
    for name in ("approach", "pick", "far"):
        assert by(second, "floor", name).key == by(first, "floor", name).key
        assert by(second, "pedestal", name).key != by(first, "pedestal", name).key


def test_coverage_names_the_failing_waypoint_and_the_margin():
    result = run()
    floor = next(c for c in result.coverage if c.base == "floor")
    assert (floor.feasible, floor.total, floor.failing_waypoint) == (2, 3, "far")
    assert floor.worst_margin is not None and floor.worst_margin > 0
    assert floor.cycle == "fail"
    assert all(s.manipulability is not None for s in result.samples if s.q)
    assert any("not a motion plan" in line for line in result.limitations)


def test_settings_are_recorded():
    result = run()
    assert result.settings == FAST
    assert result.chain.startswith("sha256:")


def test_the_service_and_mcp_tool_study_a_catalog_arm():
    from pathlib import Path

    from rdsa.catalog.files import Part, Specifications
    from rdsa.mcp.tools import TOOLS, Context, StudyInput
    from rdsa.service import Service

    arm = Part(id="analytic", name="Analytic", brand="synthetic", type="arm", description="",
               specifications=Specifications(axes=6, payload_kg=10, reach_mm=1100),
               image=Path(), package="synthetic", xacro="a.xacro", macro="a", prefix="prefix",
               flange="flange")

    class Catalog:
        parts = [arm]

        def get(self, part_id):
            return arm if part_id == "analytic" else None

    service = Service(Catalog(), expand=lambda _assembly: ARM)
    context = Context(load_catalog=Catalog, _service=service)
    task = {**TASK, "waypoints": TASK["waypoints"][:1]}
    answer = TOOLS["study_pick_place"].run(context, StudyInput(
        task=task, arm="analytic", settings=FAST,
        obstacles=[Box(id="fence", min_xyz=(3, 3, 0), max_xyz=(4, 4, 2))], link_radius_m=0.04))
    assert answer.status == "ok"
    assert "floor: 1/1 feasible" in answer.summary
    assert answer.result.collision_backend.startswith("segment-boxes-1")
    import pytest
    from rdsa.contracts.diagnostics import DiagnosticError
    with pytest.raises(DiagnosticError, match="link_radius_m"):
        service.study_pick_place(task, "analytic", obstacles=[
            {"id": "b", "min_xyz": [0, 0, 0], "max_xyz": [1, 1, 1]}])


def test_the_example_and_schema_are_current():
    """A ranking example for the page and the docs: two bases, one post, timings zeroed."""
    import json
    import os
    from pathlib import Path

    from rdsa.applications.pose_study import PoseStudy

    root = Path(__file__).resolve().parents[2]
    task = {**TASK, "waypoints": TASK["waypoints"][:2]}
    wall = Box(id="post", min_xyz=(0.3, -0.06, 0.0), max_xyz=(0.9, 0.06, 1.5))
    result = run(task, collision=SegmentBoxes([wall], radius_m=0.04))
    data = result.model_dump(mode="json", by_alias=True)
    for sample in data["samples"]:
        sample["seconds"] = 0.0  # timing is recorded, but differs on every machine
        if sample["q"]:
            sample["q"] = [round(v, 6) for v in sample["q"]]
        for key in ("fk_position_residual_m", "fk_orientation_residual_rad", "joint_margin",
                    "manipulability"):
            if sample[key] is not None:
                sample[key] = float(f"{sample[key]:.3g}")
    for c in data["coverage"]:
        if c["worst_margin"] is not None:
            c["worst_margin"] = round(c["worst_margin"], 6)
    files = {
        root / "schemas" / "examples" / "pose-study" / "analytic-two-bases.json":
            json.dumps({"task": task, "study": data}, indent=2) + "\n",
        root / "schemas" / "pose-study-1.schema.json":
            json.dumps(PoseStudy.model_json_schema(by_alias=True), indent=2) + "\n",
        # The frontend test reads its own copy: the page's Docker build sees only frontend/.
        root / "frontend" / "src" / "__tests__" / "poseStudyCase.json":
            json.dumps(data, indent=2) + "\n",
    }
    for path, text in files.items():
        if os.environ.get("RDSA_WRITE_CASES"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        assert path.read_text(encoding="utf-8") == text, path.name
