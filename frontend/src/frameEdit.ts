/**
 * Placing joint origins, joint axes and frames (#302). The definition stores every transform in
 * its parent's frame (the parent link of a joint, the link of a frame). The Designer lets the user
 * read and type a pose in three bases and converts it to the parent frame once, on apply:
 *
 *   parent  the stored numbers themselves
 *   world   the root link's frame: stored = P^-1 * W, where P is the parent link in the root
 *   local   a move in the entity's own axes, from where it is: stored = T * D
 *
 * Switching the basis only changes what is shown. Pure functions, no React; tested in
 * __tests__/frameEdit.test.ts against hand-computed poses.
 */
import * as THREE from "three";
import type { Diagnostic } from "./assemblySpec";
import { findEntity } from "./designerModel";
import { matrixOf, place } from "./designerScene";
import type { RobotDefinition, Transform, Vector3 } from "./robotDefinition";

export type Basis = "parent" | "world" | "local";
export const BASES: Basis[] = ["parent", "world", "local"];

export interface Pose {
  translation_m: Vector3;
  rpy_rad: Vector3;
}

/** Below this, a length is no length: an axis from two such points has no direction. */
export const DEGENERATE_M = 1e-6;
/** Rounding of converted numbers: a float error of 1e-17 m is no change a user made. */
const CLEAN = 1e-12;

const clean = (v: number) => (Math.abs(v) < CLEAN ? 0 : Number(v.toPrecision(15)));
const cleanV = (v: number[]) => v.map(clean) as Vector3;

/** Translation and roll, pitch, yaw (R = Rz Ry Rx) of a rigid matrix. */
export function poseOf(m: THREE.Matrix4): Pose {
  const t = new THREE.Vector3();
  const q = new THREE.Quaternion();
  m.decompose(t, q, new THREE.Vector3());
  const e = new THREE.Euler().setFromQuaternion(q, "ZYX");
  return { translation_m: cleanV(t.toArray()), rpy_rad: cleanV([e.x, e.y, e.z]) };
}

export const matrixOfPose = (p: Pose) => matrixOf({ translation_m: p.translation_m, rpy_rad: p.rpy_rad });

export type Placed = "origin" | "transform";

/** The field that places an entity in its parent: a joint's origin, a frame's transform. */
export function placedField(d: RobotDefinition, id: string): Placed | null {
  const kind = findEntity(d, id)?.kind;
  return kind === "joint" ? "origin" : kind === "frame" ? "transform" : null;
}

/** The parent link of what places an entity: the joint's parent, the frame's link. */
function parentLink(d: RobotDefinition, id: string): string | null {
  const found = findEntity(d, id);
  if (found?.kind === "joint") return found.item.parent;
  if (found?.kind === "frame") return found.item.link;
  return null;
}

/** The parent link in the root's frame, at the reference pose; null if it has no known place. */
export function parentWorld(d: RobotDefinition, id: string): THREE.Matrix4 | null {
  const link = parentLink(d, id);
  return link ? (place(d).links.get(link)?.clone() ?? null) : null;
}

/** The stored transform of an entity, or null while unknown. */
export function stored(d: RobotDefinition, id: string): Transform | null {
  const found = findEntity(d, id);
  if (found?.kind === "joint") return found.item.origin ?? null;
  if (found?.kind === "frame") return found.item.transform ?? null;
  return null;
}

/**
 * What the inspector shows for an entity in a basis. Local is a move from where it is now, so
 * it starts at zero. null: the pose is unknown, or (world) its parent has no known place.
 */
export function shownPose(d: RobotDefinition, id: string, basis: Basis): Pose | null {
  const t = stored(d, id);
  if (basis === "local") return { translation_m: [0, 0, 0], rpy_rad: [0, 0, 0] };
  if (!t) return null;
  const m = matrixOf(t);
  if (basis === "parent") return poseOf(m);
  const p = parentWorld(d, id);
  return p ? poseOf(p.multiply(m)) : null;
}

export class PlacementError extends Error {
  constructor(readonly diagnostic: Diagnostic) {
    super(diagnostic.message);
  }
}

/** The transform to store for a pose typed in a basis: converted once into the parent frame. */
export function toStored(d: RobotDefinition, id: string, basis: Basis, pose: Pose): Pose {
  if (basis === "parent") return { translation_m: cleanV(pose.translation_m), rpy_rad: cleanV(pose.rpy_rad) };
  if (basis === "local") {
    const t = stored(d, id);
    if (!t)
      throw new PlacementError({
        code: "DESIGNER_LOCAL_NEEDS_POSE",
        severity: "error",
        message: "a move in local axes needs a pose to move from",
        entity: id,
        next_action: "Give the pose in the parent or world basis first.",
      });
    return poseOf(matrixOf(t).multiply(matrixOfPose(pose)));
  }
  const p = parentWorld(d, id);
  if (!p)
    throw new PlacementError({
      code: "DESIGNER_PARENT_UNPLACED",
      severity: "error",
      message: "the parent link has no known place, so a world pose cannot be converted",
      entity: id,
      next_action: "Give the origins of the joints above it, or type the pose in the parent basis.",
    });
  return poseOf(p.invert().multiply(matrixOfPose(pose)));
}

/** A point of the root's frame in the parent frame of an entity (for a picked origin). */
export function pointInParent(d: RobotDefinition, id: string, world: Vector3): Vector3 {
  const p = parentWorld(d, id);
  if (!p) throw new PlacementError({ code: "DESIGNER_PARENT_UNPLACED", severity: "error", message: "the parent link has no known place", entity: id });
  return cleanV(new THREE.Vector3(...world).applyMatrix4(p.invert()).toArray());
}

/** The frame a joint axis is written in: the joint's own frame, in the root's frame. */
function jointWorld(d: RobotDefinition, id: string): THREE.Matrix4 | null {
  const p = parentWorld(d, id);
  const t = stored(d, id);
  return p && t ? p.multiply(matrixOf(t)) : null;
}

/**
 * A joint axis from two picked points, or from a picked surface normal, in the root's frame,
 * turned into the joint's frame and made unit length. Too short a direction is refused.
 */
export function axisFrom(d: RobotDefinition, id: string, direction: Vector3): Vector3 {
  const v = new THREE.Vector3(...direction);
  if (v.length() < DEGENERATE_M)
    throw new PlacementError({
      code: "DESIGNER_AXIS_DEGENERATE",
      severity: "error",
      message: `the two points are ${v.length().toExponential(2)} m apart: they give no direction`,
      entity: id,
      next_action: "Pick two points farther apart, on the axis of the bore, or type the axis.",
    });
  const j = jointWorld(d, id);
  if (!j)
    throw new PlacementError({
      code: "DESIGNER_PARENT_UNPLACED",
      severity: "error",
      message: "the joint has no known place, so a picked direction cannot be turned into its frame",
      entity: id,
      next_action: "Give the joint origin first, or type the axis.",
    });
  const rotation = new THREE.Matrix4().extractRotation(j).invert();
  return cleanV(v.applyMatrix4(rotation).normalize().toArray());
}

export const axisBetween = (a: Vector3, b: Vector3): Vector3 => [b[0] - a[0], b[1] - a[1], b[2] - a[2]];

/** Whether a link may become the parent of a joint: not its child and not below it. */
export function parentProblem(d: RobotDefinition, joint: string, link: string): Diagnostic | null {
  const found = findEntity(d, joint);
  if (found?.kind !== "joint") return null;
  const below = new Set<string>([found.item.child]);
  for (let grew = true; grew; ) {
    grew = false;
    for (const j of d.joints ?? []) if (below.has(j.parent) && !below.has(j.child)) {
      below.add(j.child);
      grew = true;
    }
  }
  if (!below.has(link)) return null;
  return {
    code: "DESIGNER_SELF_PARENT",
    severity: "error",
    message: link === found.item.child ? `${link} cannot hang from itself` : `${link} is below ${found.item.child}: the joints would form a loop`,
    entity: joint,
    next_action: "Choose a link above this joint, or move the child first.",
  };
}

/** The joint values to show a joint's subtree at: its lower limit, 0 and its upper limit. */
export function travel(d: RobotDefinition, id: string): { min: number | null; max: number | null } {
  const found = findEntity(d, id);
  if (found?.kind !== "joint") return { min: null, max: null };
  return { min: found.item.limit?.lower ?? null, max: found.item.limit?.upper ?? null };
}
