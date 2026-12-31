/**
 * Forward kinematics and the Jacobian of a RobotDefinition at given joint values, for the
 * debugging playground (#305).
 *
 * The Jacobian is the geometric one of a chosen frame (the TCP by default), expressed in the
 * root link's frame, with the frame's origin as the reference point: rows vx vy vz in m/s and
 * wx wy wz in rad/s per unit joint speed (rad/s or m/s). It is differentiated numerically by
 * central differences through the same forward kinematics that draws the robot (place), so a
 * coupled joint moves with its lead exactly as in the view.
 *
 * Conditioning is taken on the selected task rows only. Angular rows are multiplied by a
 * characteristic length L (m) so that every row is in metres, and the singular values of the
 * scaled matrix give: the smallest (sigma_min, m per unit joint speed), the inverse condition
 * number sigma_min / sigma_max (0 at a singularity, 1 isotropic, no unit) and Yoshikawa's
 * manipulability, the product of the singular values. The metric that flags a near
 * singularity is the inverse condition number below a threshold.
 */
import * as THREE from "three";
import { matrixOf, place } from "./designerScene";
import type { Joint, RobotDefinition, Vector3 } from "./robotDefinition";

export const TASK_ROWS = ["vx", "vy", "vz", "wx", "wy", "wz"] as const;
export type TaskRow = (typeof TASK_ROWS)[number];
/** The planar task of a robot turning about z: position in the xy plane. */
export const PLANAR_ROWS: TaskRow[] = ["vx", "vy"];
export const ALL_ROWS: TaskRow[] = [...TASK_ROWS];
/** Below this inverse condition number a pose is called near singular. */
export const NEAR_SINGULAR = 0.05;
/**
 * Numeric rank: a singular value below this fraction of the largest counts as zero. Central
 * differences carry about 1e-9 of noise, so a finer tolerance would count noise as rank.
 */
const RANK_TOLERANCE = 1e-6;
const STEP = 1e-6;

/** Joints a trajectory can drive: they move and do not follow another joint. */
export function movableJoints(d: RobotDefinition): Joint[] {
  return (d.joints ?? []).filter((j) => (j.type === "revolute" || j.type === "continuous" || j.type === "prismatic") && !j.coupling);
}

/** The pose of a frame or link in the root link's frame, or null if it cannot be placed. */
export function poseOf(d: RobotDefinition, target: string, values: Record<string, number>): THREE.Matrix4 | null {
  const { links } = place(d, values);
  const link = links.get(target);
  if (link) return link;
  const frame = (d.frames ?? []).find((f) => f.id === target);
  const at = frame && links.get(frame.link);
  if (!frame || !at || !frame.transform) return null;
  return at.clone().multiply(matrixOf(frame.transform));
}

export function positionOf(m: THREE.Matrix4): Vector3 {
  const p = new THREE.Vector3().setFromMatrixPosition(m);
  return [p.x, p.y, p.z];
}

/** The rotation vector (axis times angle) that turns b into a: log(Ra Rb^T). */
function rotationVector(a: THREE.Matrix4, b: THREE.Matrix4): Vector3 {
  const qa = new THREE.Quaternion().setFromRotationMatrix(a);
  const qb = new THREE.Quaternion().setFromRotationMatrix(b);
  const q = qa.multiply(qb.invert());
  if (q.w < 0) q.set(-q.x, -q.y, -q.z, -q.w);
  const s = Math.hypot(q.x, q.y, q.z);
  if (s < 1e-15) return [0, 0, 0];
  const angle = 2 * Math.atan2(s, q.w);
  return [(q.x / s) * angle, (q.y / s) * angle, (q.z / s) * angle];
}

export interface JacobianResult {
  /** Joint ids, one per column. */
  joints: string[];
  /** 6 x n: vx vy vz wx wy wz, in the root link's frame, at the target's origin. */
  matrix: number[][];
}

/** The geometric Jacobian of a target frame or link, or null if it cannot be placed. */
export function jacobian(d: RobotDefinition, target: string, values: Record<string, number>): JacobianResult | null {
  if (!poseOf(d, target, values)) return null;
  const joints = movableJoints(d).map((j) => j.id);
  const matrix: number[][] = TASK_ROWS.map(() => joints.map(() => 0));
  joints.forEach((id, column) => {
    const at = values[id] ?? 0;
    const plus = poseOf(d, target, { ...values, [id]: at + STEP })!;
    const minus = poseOf(d, target, { ...values, [id]: at - STEP })!;
    const a = positionOf(plus);
    const b = positionOf(minus);
    const w = rotationVector(plus, minus);
    for (let k = 0; k < 3; k++) {
      matrix[k][column] = (a[k] - b[k]) / (2 * STEP);
      matrix[k + 3][column] = w[k] / (2 * STEP);
    }
  });
  return { joints, matrix };
}

/** Eigenvalues of a small symmetric matrix by Jacobi rotations, largest first. */
export function symmetricEigenvalues(input: number[][]): number[] {
  const n = input.length;
  const a = input.map((row) => [...row]);
  for (let sweep = 0; sweep < 100; sweep++) {
    let off = 0;
    for (let p = 0; p < n; p++) for (let q = p + 1; q < n; q++) off += a[p][q] * a[p][q];
    if (off < 1e-30) break;
    for (let p = 0; p < n; p++) {
      for (let q = p + 1; q < n; q++) {
        if (Math.abs(a[p][q]) < 1e-300) continue;
        const theta = (a[q][q] - a[p][p]) / (2 * a[p][q]);
        const t = Math.sign(theta || 1) / (Math.abs(theta) + Math.sqrt(theta * theta + 1));
        const c = 1 / Math.sqrt(t * t + 1);
        const s = t * c;
        for (let k = 0; k < n; k++) {
          const akp = a[k][p];
          const akq = a[k][q];
          a[k][p] = c * akp - s * akq;
          a[k][q] = s * akp + c * akq;
        }
        for (let k = 0; k < n; k++) {
          const apk = a[p][k];
          const aqk = a[q][k];
          a[p][k] = c * apk - s * aqk;
          a[q][k] = s * apk + c * aqk;
        }
      }
    }
  }
  return a.map((row, i) => row[i]).sort((x, y) => y - x);
}

/** Singular values of an m x n matrix, largest first: min(m, n) of them. */
export function singularValues(m: number[][]): number[] {
  const rows = m.length;
  const cols = rows ? m[0].length : 0;
  if (!rows || !cols) return [];
  const small = Math.min(rows, cols);
  const gram: number[][] = Array.from({ length: small }, () => Array<number>(small).fill(0));
  for (let i = 0; i < small; i++) {
    for (let j = i; j < small; j++) {
      let sum = 0;
      if (rows <= cols) for (let k = 0; k < cols; k++) sum += m[i][k] * m[j][k];
      else for (let k = 0; k < rows; k++) sum += m[k][i] * m[k][j];
      gram[i][j] = gram[j][i] = sum;
    }
  }
  return symmetricEigenvalues(gram).map((e) => Math.sqrt(Math.max(0, e)));
}

export interface Conditioning {
  rows: TaskRow[];
  characteristicLength: number;
  singular: number[];
  sigmaMin: number;
  sigmaMax: number;
  /** sigma_min / sigma_max: 0 at a singularity, 1 isotropic. */
  inverseCondition: number;
  /** Product of the singular values (Yoshikawa), in m^k for k task rows. */
  manipulability: number;
  rank: number;
  nearSingular: boolean;
}

/** Conditioning of the selected task rows of a Jacobian, with angular rows scaled by L. */
export function conditioning(j: JacobianResult, rows: TaskRow[], characteristicLength: number, threshold = NEAR_SINGULAR): Conditioning {
  const picked = rows.map((r) => {
    const index = TASK_ROWS.indexOf(r);
    const scale = index >= 3 ? characteristicLength : 1;
    return j.matrix[index].map((v) => v * scale);
  });
  const singular = singularValues(picked);
  const sigmaMax = singular[0] ?? 0;
  const sigmaMin = singular.length ? singular[singular.length - 1] : 0;
  // Fewer joints than task rows: the missing singular values are zero.
  const short = rows.length > j.joints.length;
  const floor = RANK_TOLERANCE * Math.max(1, sigmaMax);
  const rank = singular.filter((s) => s > floor).length;
  const inverseCondition = short || sigmaMax <= floor ? 0 : sigmaMin / sigmaMax;
  return {
    rows,
    characteristicLength,
    singular,
    sigmaMin: short ? 0 : sigmaMin,
    sigmaMax,
    inverseCondition,
    manipulability: short ? 0 : singular.reduce((p, s) => p * s, 1),
    rank,
    nearSingular: inverseCondition < threshold,
  };
}

/** The same definition with one joint's axis turned around: to test a reversed-axis guess. */
export function withAxisFlipped(d: RobotDefinition, joint: string): RobotDefinition {
  return {
    ...d,
    joints: (d.joints ?? []).map((j) => (j.id === joint && j.axis ? { ...j, axis: [-j.axis[0], -j.axis[1], -j.axis[2]] as Vector3 } : j)),
  };
}

/** The frame a playground follows by default: the TCP, else the flange, else the last link. */
export function defaultTarget(d: RobotDefinition): string | null {
  const frames = d.frames ?? [];
  const tcp = frames.find((f) => f.role === "tcp" && f.transform) ?? frames.find((f) => f.role === "flange" && f.transform);
  if (tcp) return tcp.id;
  const children = new Set((d.joints ?? []).map((j) => j.child));
  const leaves = (d.links ?? []).filter((l) => children.has(l.id) && !(d.joints ?? []).some((j) => j.parent === l.id));
  return leaves[0]?.id ?? d.root ?? null;
}
