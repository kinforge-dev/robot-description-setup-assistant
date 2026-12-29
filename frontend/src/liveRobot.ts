import { Euler, Quaternion, Vector3 } from "three";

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

/** Where a joint is on its parent link, and how it moves. */
function read(joint: Element) {
  const [x, y, z] = numbers(joint, "origin", "xyz", "0 0 0");
  const [roll, pitch, yaw] = numbers(joint, "origin", "rpy", "0 0 0");
  const [ax, ay, az] = numbers(joint, "axis", "xyz", "1 0 0");
  return {
    linear: joint.getAttribute("type") === "prismatic",
    place: new Vector3(x, y, z),
    turn: new Quaternion().setFromEuler(new Euler(roll, pitch, yaw, "ZYX")),
    axis: new Vector3(ax, ay, az).normalize(),
  };
}

function joints(urdf: string): Map<string, Element> {
  const robot = new DOMParser().parseFromString(urdf, "application/xml").documentElement;
  const found = [...robot.children].filter((element) => element.tagName === "joint");
  return new Map(found.map((joint) => [joint.getAttribute("name") ?? "", joint]));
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
  const mine = joints(model);
  const theirs = joints(described);
  const where = `${topic.slice(0, topic.lastIndexOf("/"))}/robot_description`;
  const differs = moving.filter((name) => {
    const [a, b] = [mine.get(name), theirs.get(prefix + name)];
    if (!a || !b) return true;
    const [p, q] = [read(a), read(b)];
    const near =
      p.linear === q.linear &&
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
