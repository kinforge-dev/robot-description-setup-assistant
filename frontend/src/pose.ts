import * as THREE from "three";
import type { URDFRobot } from "urdf-loader";

export type Pose = Record<string, number>;

type UrdfObject = THREE.Object3D & {
  isURDFLink?: boolean;
  isURDFVisual?: boolean;
};

/** Where the user put the joints, and the robot that it is for. */
export interface SavedPose {
  key?: string;
  pose: Pose;
}

export interface JointRange {
  min: number;
  max: number;
  linear: boolean; // in meters, otherwise in radians
}

export function jointRange(robot: URDFRobot, name: string): JointRange {
  const joint = robot.joints[name];
  const linear = joint.jointType === "prismatic";
  const min = Number(joint.limit?.lower);
  const max = Number(joint.limit?.upper);
  if (joint.jointType !== "continuous" && max > min) return { min, max, linear };
  return linear
    ? { min: -1, max: 1, linear }
    : { min: -Math.PI, max: Math.PI, linear };
}

export function formatJointValue(value: number, linear: boolean): string {
  const text = linear
    ? `${Math.round(value * 1000)} mm`
    : `${Math.round(THREE.MathUtils.radToDeg(value))}°`;
  return text.replace(/^-0(?=\D)/, "0");
}

/** All joints at zero, or as near to it as their limits allow. */
export function homePose(ranges: Record<string, JointRange>): Pose {
  return Object.fromEntries(
    Object.entries(ranges).map(([name, { min, max }]) => [
      name,
      THREE.MathUtils.clamp(0, min, max),
    ]),
  );
}

export function applyPose(robot: URDFRobot, pose: Pose): void {
  for (const [name, value] of Object.entries(pose)) {
    robot.setJointValue(name, value);
  }
  robot.updateMatrixWorld(true);
}

const pairKey = (a: string, b: string) => (a < b ? `${a}|${b}` : `${b}|${a}`);

/** Group each link's own visual meshes (by owning link name). */
function collectLinkMeshes(robot: URDFRobot): Map<string, THREE.Object3D[]> {
  const groups = new Map<string, THREE.Object3D[]>();
  robot.traverse((object) => {
    if (!(object as UrdfObject).isURDFVisual) return;
    let link: UrdfObject | null = object.parent;
    while (link && !link.isURDFLink) link = link.parent;
    if (link) groups.set(link.name, [...(groups.get(link.name) ?? []), object]);
  });
  return groups;
}

/** Pairs of links directly connected by a joint (always "touch"; ignore). */
function buildAdjacency(robot: URDFRobot): Set<string> {
  const pairs = new Set<string>();
  for (const joint of Object.values(robot.joints)) {
    let parent = joint.parent as UrdfObject | null;
    while (parent && !parent.isURDFLink) parent = parent.parent;
    const child = joint.children.find((c) => (c as UrdfObject).isURDFLink);
    if (parent && child) pairs.add(pairKey(parent.name, child.name));
  }
  return pairs;
}

/**
 * How many pairs of links may overlap. An estimate for choosing a picture, no collision
 * check: it compares boxes around the visual meshes, made smaller, and so it both misses
 * overlaps and finds some that are none.
 */
function possibleOverlaps(
  groups: Map<string, THREE.Object3D[]>,
  adjacent: Set<string>,
): number {
  const names = [...groups.keys()];
  const center = new THREE.Vector3();
  const size = new THREE.Vector3();
  const boxes = names.map((name) => {
    const box = new THREE.Box3();
    for (const mesh of groups.get(name)!) box.expandByObject(mesh);
    if (!box.isEmpty()) {
      box.getCenter(center);
      box.getSize(size).multiplyScalar(0.8); // a box is larger than its link
      box.setFromCenterAndSize(center, size);
    }
    return box;
  });
  let count = 0;
  for (let i = 0; i < names.length; i++) {
    for (let j = i + 1; j < names.length; j++) {
      if (adjacent.has(pairKey(names[i], names[j]))) continue;
      if (boxes[i].isEmpty() || boxes[j].isEmpty()) continue;
      if (boxes[i].intersectsBox(boxes[j])) count++;
    }
  }
  return count;
}

/** What a random pose is, for the user. */
export function randomPoseNote(overlaps: number): string {
  return overlaps > 0
    ? "Parts may overlap in this pose. This is an estimate from boxes around the links."
    : "Chosen by an estimate from boxes around the links, not a collision check.";
}

const ATTEMPTS = 60;

/** Move the robot to a random pose, the one of some that seems to overlap the least. */
export function randomPose(
  robot: URDFRobot,
  ranges: Record<string, JointRange>,
): { pose: Pose; overlaps: number } {
  const groups = collectLinkMeshes(robot);
  const adjacent = buildAdjacency(robot);
  let best: Pose = {};
  let bestScore = Infinity;
  for (let attempt = 0; attempt < ATTEMPTS && bestScore > 0; attempt++) {
    const pose = Object.fromEntries(
      Object.entries(ranges).map(([name, { min, max }]) => [
        name,
        min + Math.random() * (max - min),
      ]),
    );
    applyPose(robot, pose);
    const score = possibleOverlaps(groups, adjacent);
    if (score < bestScore) {
      bestScore = score;
      best = pose;
    }
  }
  applyPose(robot, best);
  return { pose: best, overlaps: bestScore };
}
