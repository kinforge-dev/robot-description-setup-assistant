"""What each capability needs, per target (#331). Reviewed, versioned data; no code runs here.

A capability is one thing a user may want to do next with a model: look at it, plan with it,
simulate its masses, drive it, load it in a runtime, compare two runtimes, move a gripper. Each
needs its own checks. A capability depends only on the capabilities it really needs, so a passing
dynamics audit never stands in for a plan and a plan never stands in for dynamics.

A requirement is met by any one of its evidence keys (fnmatch patterns over the keys of
rdsa.readiness.evidence). When several current reports speak to it, a failure wins.

Raise VERSION when a requirement changes meaning; the matrix names it.
"""
from __future__ import annotations

from dataclasses import dataclass, field

VERSION = "1"


@dataclass(frozen=True)
class Requirement:
    id: str
    title: str
    any_of: tuple[str, ...]  # evidence keys or patterns; empty: RDSA has no check for it yet
    required: bool = True


@dataclass(frozen=True)
class Capability:
    id: str
    title: str
    means: str  # what a pass means, and nothing more
    not_claimed: str  # what a pass does not mean
    depends_on: tuple[str, ...] = ()
    features: tuple[str, ...] = ()  # applies only to a model with one of these features


@dataclass(frozen=True)
class TargetProfile:
    target: str
    title: str
    requirements: dict[str, tuple[Requirement, ...]]  # capability -> what it needs
    inapplicable: dict[str, str] = field(default_factory=dict)  # capability -> why


CAPABILITIES: tuple[Capability, ...] = (
    Capability("geometry", "Geometry",
               "Every visual and collision shape is present, readable and named.",
               "Not that the shapes match the real robot, or that collision shapes are tight."),
    Capability("kinematics", "Kinematics",
               "One tree of links, joints with axes, types and limits, mimic couplings intact.",
               "Not that joint origins match the real robot: only the checks listed ran."),
    Capability("planning", "Planning inputs",
               "A motion planner has collision shapes and joint limits to work with.",
               "No plan was computed and no SRDF was checked; not a collision-free path.",
               depends_on=("geometry", "kinematics")),
    Capability("dynamics.passive", "Passive dynamics",
               "Every moving body has a positive, plausible mass and inertia for this target.",
               "Not measured masses, friction or damping; not that the robot behaves as built.",
               depends_on=("kinematics",)),
    Capability("dynamics.driven", "Driven dynamics",
               "Driven joints have effort and velocity limits to drive them with.",
               "Not controller gains, motor models or real torque capacity.",
               depends_on=("dynamics.passive",)),
    Capability("runtime", "Runtime execution",
               "This target's runtime loaded the exported bytes and its frames were checked.",
               "Not behaviour over time, contact or control, and only in the versions named.",
               depends_on=("kinematics",)),
    Capability("paired_runtime", "Paired runtimes",
               "Two runtimes loaded the export and both agree with independently computed "
               "poses.",
               "Kinematics only: frame poses, joint directions, limits and jaw opening.",
               depends_on=("runtime",)),
    Capability("gripper.motion", "Gripper motion",
               "The jaw opens and closes as specified in the runtimes that ran.",
               "Not grip force, holding a part, or contact.",
               depends_on=("kinematics",), features=("gripper",)),
    Capability("gripper.force", "Grasp force", "The gripper holds the rated force.",
               "RDSA has no check for this.", depends_on=("gripper.motion",),
               features=("gripper",)),
    Capability("contact", "Contact response",
               "Contacts between the gripper and a part behave as on the real robot.",
               "RDSA has no check for this.", depends_on=("gripper.motion",),
               features=("gripper",)),
)
BY_ID = {c.id: c for c in CAPABILITIES}

R = Requirement
GEOMETRY = (R("visual", "visual shapes", ("doctor.geometry.visual",)),
            R("collision", "collision shapes", ("doctor.geometry.collision",)))
KINEMATICS = (R("tree", "one tree", ("doctor.tree", "physical.*.root")),
              R("joints", "joint axes, types and limits", ("doctor.joints", "physical.*.joints")),
              R("mimic", "mimic couplings", ("physical.*.mimic",), required=False))
PLANNING = (R("collision", "collision shapes", ("doctor.geometry.collision",)),
            R("limits", "joint limits", ("doctor.joints", "physical.*.joints")),
            R("plan", "a plan computed by a planner", (), required=False))


def _gripper(runtime: str | None) -> dict[str, tuple[Requirement, ...]]:
    """Jaw motion as this target's own runtime measured it; force and contact have no check."""
    return {"gripper.motion": (R("jaw", "measured jaw opening",
                                 (f"gate.{runtime}.jaw_opening",) if runtime else ()),),
            "gripper.force": (R("force", "grasp force under load", ()),),
            "contact": (R("contact", "contact with a part", ()),)}


def _dynamics(profile: str) -> dict[str, tuple[Requirement, ...]]:
    return {
        "dynamics.passive": (
            R("units", "plausible units", (f"physical.{profile}.units",)),
            R("inertia", "valid inertials", (f"physical.{profile}.inertia",)),
            R("bodies", "every moving body has mass", (f"physical.{profile}.bodies",)),
            R("provenance", "where the values come from", (f"physical.{profile}.provenance",),
              required=False)),
        "dynamics.driven": (R("actuators", "effort and velocity of driven joints",
                              (f"physical.{profile}.actuators",)),),
    }


NO_MASSES = "this target draws frames and shapes and uses no masses"
FILE_ONLY = "a file format: no runtime of its own loads it here"
NOT_GATED = "the paired-runtime gate (#316) compares TF and MuJoCo"

PROFILES: dict[str, TargetProfile] = {p.target: p for p in (
    TargetProfile("ros2_description", "ROS 2 description package", {
        "geometry": GEOMETRY, "kinematics": KINEMATICS, "planning": PLANNING,
        "runtime": (R("build", "colcon build of the package", ("verify.ros2_description.build",)),
                    R("launch", "robot_state_publisher on the built package",
                      ("verify.ros2_description.check", "gate.tf.ran")),
                    R("frames", "TF frames against the oracle", ("gate.tf.frames",),
                      required=False)),
        "paired_runtime": (R("paired", "TF and MuJoCo against the oracle",
                             ("gate.paired_runtime",)),),
        **_gripper("tf")},
        inapplicable={"dynamics.passive": NO_MASSES, "dynamics.driven": NO_MASSES}),
    TargetProfile("urdf", "URDF file", {
        "geometry": GEOMETRY, "kinematics": KINEMATICS, "planning": PLANNING},
        inapplicable={"dynamics.passive": NO_MASSES, "dynamics.driven": NO_MASSES,
                      "runtime": FILE_ONLY, "paired_runtime": FILE_ONLY,
                      "gripper.motion": FILE_ONLY, "gripper.force": FILE_ONLY,
                      "contact": FILE_ONLY}),
    TargetProfile("mjcf", "MuJoCo MJCF", {
        "geometry": GEOMETRY, "kinematics": KINEMATICS, **_dynamics("mjcf"),
        "runtime": (R("compile", "MuJoCo compiles the model",
                      ("verify.mjcf.mjcf_compile", "doctor.runtime.mujoco", "gate.mujoco.ran")),
                    R("frames", "MuJoCo frames checked",
                      ("verify.mjcf.mjcf_poses", "gate.mujoco.frames"))),
        "paired_runtime": (R("paired", "TF and MuJoCo against the oracle",
                             ("gate.paired_runtime",)),),
        **_gripper("mujoco")},
        inapplicable={"planning": "planning uses the ROS 2 package or URDF"}),
    TargetProfile("usd_stage", "OpenUSD stage", {
        "geometry": GEOMETRY, "kinematics": KINEMATICS, **_dynamics("isaac"),
        "runtime": (R("stage", "the stage opens with its dependencies",
                      ("verify.usd_stage.usd_stage",)),
                    R("frames", "frames of the stage at zero",
                      ("verify.usd_stage.usd_poses_zero",)),
                    R("physics", "articulation and physics schemas",
                      ("verify.usd_stage.usd_physics",), required=False))},
        inapplicable={"planning": "planning uses the ROS 2 package or URDF",
                      "paired_runtime": NOT_GATED, "gripper.motion": NOT_GATED,
                      "gripper.force": NOT_GATED, "contact": NOT_GATED}),
    TargetProfile("isaac_sim", "Isaac Sim articulation", {
        "geometry": GEOMETRY, "kinematics": KINEMATICS, **_dynamics("isaac"),
        # Only Isaac Sim itself can say that it simulates the articulation. An OpenUSD read is
        # optional evidence here and never meets the requirement.
        "runtime": (R("articulation", "Isaac Sim loads and steps the articulation",
                      ("verify.isaac_sim.articulation",)),
                    R("stage", "the stage opens in OpenUSD", ("verify.usd_stage.usd_stage",),
                      required=False)),
        "paired_runtime": (R("paired", "Isaac Sim in the paired gate", ()),),
        **_gripper(None)},
        inapplicable={"planning": "planning uses the ROS 2 package or URDF"}),
)}
for _alias in ("urdf_bundle", "xacro"):
    PROFILES[_alias] = TargetProfile(_alias, PROFILES["urdf"].title.replace(
        "URDF file", {"urdf_bundle": "URDF with its meshes", "xacro": "Editable xacro"}[_alias]),
        PROFILES["urdf"].requirements, PROFILES["urdf"].inapplicable)
