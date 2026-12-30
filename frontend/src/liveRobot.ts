import { Euler, Matrix4, Quaternion, Vector3 } from "three";

/** Whether the robot that ROS describes is the one in view. */
export interface Match {
  same: boolean;
  text: string;
}

// More than rounding, less than between two robots of a series.
const NEAR_M = 0.005;
const NEAR_RAD = 0.01;

function numbers(joint: Element, tag: string, attribute: string, missing: string): number[] {
  const text = joint.querySelector(`:scope > ${tag}`)?.getAttribute(attribute) ?? missing;
  return text.trim().split(/\s+/).map(Number);
}

function origin(joint: Element): Matrix4 {
  const [x, y, z] = numbers(joint, "origin", "xyz", "0 0 0");
  const [roll, pitch, yaw] = numbers(joint, "origin", "rpy", "0 0 0");
  return new Matrix4().compose(
    new Vector3(x, y, z),
    new Quaternion().setFromEuler(new Euler(roll, pitch, yaw, "ZYX")),
    new Vector3(1, 1, 1),
  );
}

const end = (joint: Element, tag: string) =>
  joint.querySelector(`:scope > ${tag}`)?.getAttribute("link") ?? "";

interface Robot {
  joints: Map<string, Element>;
  above: Map<string, Element>; // child link -> its joint
}

function robotOf(urdf: string): Robot {
  const root = new DOMParser().parseFromString(urdf, "application/xml").documentElement;
  const found = [...root.children].filter((element) => element.tagName === "joint");
  return {
    joints: new Map(found.map((joint) => [joint.getAttribute("name") ?? "", joint])),
    above: new Map(found.filter((j) => end(j, "child")).map((joint) => [end(joint, "child"), joint])),
  };
}

const moves = (joint: Element) => (joint.getAttribute("type") ?? "fixed") !== "fixed";

/**
 * Where a joint is, and how it moves: from the moving joint before it, through the fixed
 * joints between them, such as a spacer. For the first moving joint only its own origin
 * counts, so that a pedestal or a mounting plate below the arm is no other robot.
 */
function read(robot: Robot, joint: Element) {
  const place = origin(joint);
  let before: string | null = null;
  const seen = new Set<Element>([joint]);
  let link = end(joint, "parent");
  const fixed: Matrix4[] = [];
  for (let up = robot.above.get(link); up && !seen.has(up); up = robot.above.get(link)) {
    seen.add(up);
    if (moves(up)) {
      before = up.getAttribute("name");
      break;
    }
    fixed.push(origin(up));
    link = end(up, "parent");
  }
  if (before !== null) for (const step of fixed) place.premultiply(step);
  const at = new Vector3();
  const turn = new Quaternion();
  place.decompose(at, turn, new Vector3());
  const [ax, ay, az] = numbers(joint, "axis", "xyz", "1 0 0");
  return {
    linear: joint.getAttribute("type") === "prismatic",
    before,
    place: at,
    turn,
    axis: new Vector3(ax, ay, az).normalize(),
  };
}

/**
 * Compare where the moving joints are, and their axes. Not the meshes and limits: these can
 * differ in the set-up of one robot. The other robot can have more joints, such as a gripper.
 */
export function compareRobots(
  model: string,
  described: string,
  prefix: string,
  moving: string[],
  topic: string,
): Match {
  const mine = robotOf(model);
  const theirs = robotOf(described);
  const where = `${topic.slice(0, topic.lastIndexOf("/"))}/robot_description`;
  const differs = moving.filter((name) => {
    const [a, b] = [mine.joints.get(name), theirs.joints.get(prefix + name)];
    if (!a || !b) return true;
    const [p, q] = [read(mine, a), read(theirs, b)];
    const near =
      p.linear === q.linear &&
      (p.before === null ? q.before === null : q.before === prefix + p.before) &&
      p.place.distanceTo(q.place) <= NEAR_M &&
      p.turn.angleTo(q.turn) <= NEAR_RAD &&
      p.axis.angleTo(q.axis) <= NEAR_RAD;
    return !near; // also when a number is not one
  });
  return differs.length === 0
    ? { same: true, text: `Joints and dimensions match ${where}.` }
    : {
        same: false,
        text: `${where} describes another robot: ${differs.length} of ${moving.length} joints differ, such as ${prefix}${differs[0]}.`,
      };
}
