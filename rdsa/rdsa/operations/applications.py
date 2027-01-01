"""screen_pick_place (#326), compose_scene (#263) and study_pick_place (#327).

An operation of every interface (#467); rdsa.mcp.tools still names it."""
from __future__ import annotations

from typing import Any

from pydantic import Field

from rdsa.applications.pick_place import Screen
from rdsa.applications.pose_study import Box, PoseStudy, Settings
from rdsa.contracts.scene import SceneReport
from rdsa.operations import (
    Envelope,
    Model,
    Needs,
    Operation,
    register,
    short,
)
from rdsa.operations.session import Context

Tool = Operation


# screen_pick_place (#326) ----------------------------------------------------------------------


class ScreenInput(Model):
    task: dict[str, Any] = Field(description="An rdsa.pick-place-task 1.x: frames, masses, "
                                 "tool, adapters, base poses and waypoints; see "
                                 "schemas/pick-place-task-1.schema.json")
    catalog_revision: str | None = Field(
        default=None, description="The revision you saw; a changed catalog is refused")


def screen_pick_place(context: Context, args: ScreenInput) -> Envelope:
    result: Screen = context.service().screen_pick_place(args.task, args.catalog_revision)
    counts = {s: sum(c.status == s for c in result.candidates) for s in ("candidate",
                                                                         "incomplete")}
    summary = (f"at least {result.carried_lower_bound_kg:g} kg carried; "
               f"{counts['candidate']} candidates, {counts['incomplete']} incomplete, "
               f"{len(result.excluded)} excluded; advisory, no pose study")
    if result.question is None:
        return Envelope[Screen](status="ok", summary=short(summary),
                                diagnostics=list(result.diagnostics), result=result)
    q = result.question
    return Envelope[Screen](
        status="needs_input", summary=short(f"{summary}. Next: {q.field}"),
        diagnostics=list(result.diagnostics),
        needs=Needs(field=f"task.{q.field}", question=q.question), result=result)


register(Tool(
    name="screen_pick_place", title="Screen arms for a pick-and-place task",
    description="Screen every catalog arm against a pick-and-place task: the masses the arm "
    "carries (workpiece, tool, adapters) by the payload rules, the gripper on its own, arm "
    "constraints and a nominal reach screen from each candidate base pose. Each arm is a "
    "candidate, incomplete or excluded, with a trace to the catalog revision and rule. Unknowns "
    "stay unknown; the one most useful missing field comes back as needs. Advisory: no "
    "inverse kinematics, wrist load or collision check.",
    input=ScreenInput, output=Screen, run=screen_pick_place))


# compose_scene (#263) --------------------------------------------------------------------------


class SceneInput(Model):
    scene: dict[str, Any] = Field(description="An rdsa.scene 1.x (schemas/scene-1.schema.json): "
                                  "robots, fixtures, sensor frames and task poses in one world")
    include_urdf: bool = Field(default=False, description="Return the cell URDF as text too")


def compose_scene(context: Context, args: SceneInput) -> Envelope:
    result: SceneReport = context.service().compose_scene(args.scene, args.include_urdf)
    robots = len(result.names)
    whole = [t.target for t in result.targets if t.holds == "whole_cell"]
    summary = (f"{result.scene}: {len(result.frames)} frames, {robots} robots resolved; "
               f"whole cell in {', '.join(whole)}, other targets per robot or not at all")
    errors = [d for d in result.diagnostics if d.severity == "error"]
    return Envelope[SceneReport](status="error" if errors else "ok", summary=short(summary),
                                 diagnostics=list(result.diagnostics), result=result)


register(Tool(
    name="compose_scene", title="Compose a workcell scene",
    description="Check a workcell scene (several robot instances with their own TF prefix and "
    "namespace, fixtures, sensor frames and task poses under one world) and compose it once: "
    "every frame in world, each robot's assembly resolved and prefixed into one cell URDF, the "
    "name map per robot, and which export targets hold the whole cell, one robot at a time or "
    "none. Fixtures are envelopes, sensors frames only. Writes nothing.",
    input=SceneInput, output=SceneReport, run=compose_scene))


# study_pick_place (#327) -----------------------------------------------------------------------


class StudyInput(Model):
    task: dict[str, Any] = Field(description="An rdsa.pick-place-task 1.x with base poses, "
                                 "waypoints and the complete tool transform")
    arm: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=100,
                     description="Catalog id, such as a candidate of screen_pick_place")
    settings: Settings = Field(default_factory=Settings,
                               description="Solver, seeds, budget and tolerances; recorded")
    obstacles: list[Box] = Field(default_factory=list,
                                 description="Boxes in world, m. None: collisions unknown")
    link_radius_m: float | None = Field(default=None, gt=0, description="Capsule radius that "
                                        "stands in for the arm's links; needed with obstacles")


def study_pick_place(context: Context, args: StudyInput) -> Envelope:
    result: PoseStudy = context.service().study_pick_place(
        args.task, args.arm, args.settings.model_dump(),
        [b.model_dump() for b in args.obstacles], args.link_radius_m)
    parts = [f"{c.base}: {c.feasible}/{c.total} feasible, cycle {c.cycle}"
             for c in result.coverage]
    return Envelope[PoseStudy](status="ok", summary=short(f"{args.arm}: " + "; ".join(parts)
                                                          + ". Sampled, not a motion plan"),
                               result=result)


register(Tool(
    name="study_pick_place", title="Study the poses of a pick-and-place task",
    description="For one arm, solve every base pose and waypoint of a task by bounded inverse "
    "kinematics from recorded seeds, check each witness with independent forward kinematics, "
    "and report joint margins, manipulability, sampled collisions with box obstacles and "
    "coverage per base. Timeouts are unresolved, never impossible; without obstacles collisions "
    "are unknown. Needs ROS and xacro for catalog arms. Advisory: not a motion plan.",
    input=StudyInput, output=PoseStudy, run=study_pick_place, slow=True))
