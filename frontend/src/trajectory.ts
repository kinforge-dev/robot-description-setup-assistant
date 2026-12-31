/**
 * Timestamped joint trajectories for the debugging playground (#305): reading, sampling at a
 * time and the checks that point to an exact sample.
 *
 * A trajectory file (rdsa.trajectory 1.0, schemas/trajectory-1.schema.json) states its joint
 * names, time and position units, interpolation policy and frame; nothing is guessed from
 * column order or names. A malformed timestamp or an unknown joint refuses the file, never
 * re-sorts or drops rows quietly. Values are kept in SI (s, rad, m) after reading.
 *
 * Playback only poses the drawing. Nothing here sends a command to a robot or a driver.
 */
import { NEAR_SINGULAR, conditioning, jacobian, movableJoints, poseOf, positionOf, withAxisFlipped, type TaskRow } from "./kinematics";
import type { RobotDefinition, Vector3 } from "./robotDefinition";

export const TRAJECTORY_SCHEMA = "rdsa.trajectory";
export const TRAJECTORY_VERSION = "1.0";
export const INTERPOLATIONS = ["linear", "hold"] as const;
export type Interpolation = (typeof INTERPOLATIONS)[number];
const TIME: Record<string, number> = { s: 1, ms: 1e-3 };
const ANGLE: Record<string, number> = { rad: 1, deg: Math.PI / 180 };
const LENGTH: Record<string, number> = { m: 1, mm: 1e-3 };
/** Larger files are refused: the page holds every sample in memory. */
export const MAX_POINTS = 200_000;
/** The checks and plots look at no more samples than this, evenly spread, and say so. */
export const MAX_ANALYSED = 2_000;
/** A recorded TCP farther than this from the model's is a mismatch. */
export const TCP_TOLERANCE_M = 0.001;

export interface TrajectoryProblem {
  code: string;
  message: string;
  /** The sample it is about, counted from 0, when it is about one. */
  sample?: number;
  joint?: string;
}

export interface Trajectory {
  name: string;
  /** Joint ids of the definition, one per column of q. */
  joints: string[];
  interpolation: Interpolation;
  /** The definition's root link: the frame the motion and any recorded TCP are in. */
  frame: string;
  /** Seconds, strictly increasing. */
  t: number[];
  /** Per sample, per joint: rad or m. */
  q: number[][];
  /** A recorded TCP position per sample, in metres in the root frame, if the file has one. */
  recorded?: { frame: string; origin: string; positions: Vector3[] };
}

export type ReadResult = { ok: true; trajectory: Trajectory; warnings: TrajectoryProblem[] } | { ok: false; errors: TrajectoryProblem[] };

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

/** Read a trajectory file against a definition. All problems are listed, not only the first. */
export function readTrajectory(text: string, d: RobotDefinition): ReadResult {
  const errors: TrajectoryProblem[] = [];
  const warnings: TrajectoryProblem[] = [];
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch (e) {
    return { ok: false, errors: [{ code: "TRAJECTORY_NOT_JSON", message: `The file is not JSON: ${(e as Error).message}` }] };
  }
  if (!isObject(raw) || raw.schema !== TRAJECTORY_SCHEMA || raw.version !== TRAJECTORY_VERSION) {
    return { ok: false, errors: [{ code: "TRAJECTORY_SCHEMA", message: `Not a trajectory file: expected schema "${TRAJECTORY_SCHEMA}" version "${TRAJECTORY_VERSION}".` }] };
  }
  const units = isObject(raw.units) ? raw.units : {};
  const time = TIME[String(units.time)];
  const angle = ANGLE[String(units.angle)];
  const length = LENGTH[String(units.length)];
  if (!time) errors.push({ code: "TRAJECTORY_UNITS", message: `units.time must be one of ${Object.keys(TIME).join(", ")}; it is not guessed.` });
  if (!angle) errors.push({ code: "TRAJECTORY_UNITS", message: `units.angle must be one of ${Object.keys(ANGLE).join(", ")}; it is not guessed.` });
  if (!length) errors.push({ code: "TRAJECTORY_UNITS", message: `units.length must be one of ${Object.keys(LENGTH).join(", ")}; it is not guessed.` });
  const interpolation = raw.interpolation as Interpolation;
  if (!INTERPOLATIONS.includes(interpolation)) {
    errors.push({ code: "TRAJECTORY_INTERPOLATION", message: `interpolation must be "linear" or "hold" (the value of the last sample until the next).` });
  }
  if (raw.frame !== d.root) {
    errors.push({ code: "TRAJECTORY_FRAME", message: `frame is ${JSON.stringify(raw.frame)}, but the definition's root link is ${JSON.stringify(d.root)}; only motion in the root frame can be shown.` });
  }
  const all = d.joints ?? [];
  const movable = movableJoints(d);
  const names = Array.isArray(raw.joint_names) ? raw.joint_names : null;
  if (!names || !names.length || names.some((n) => typeof n !== "string")) {
    errors.push({ code: "TRAJECTORY_JOINTS", message: "joint_names must list the joint ids of the definition, one per position column." });
  }
  const joints = (names ?? []) as string[];
  joints.forEach((name, column) => {
    const joint = all.find((j) => j.id === name);
    if (!joint) {
      const named = all.filter((j) => j.name === name);
      const hint = named.length === 1 ? ` A joint is named "${name}": its id is "${named[0].id}".` : "";
      errors.push({ code: "TRAJECTORY_UNKNOWN_JOINT", message: `Column ${column + 1}: "${name}" is not a joint of ${d.id}.${hint}`, joint: name });
    } else if (!movable.includes(joint)) {
      errors.push({
        code: "TRAJECTORY_NOT_MOVABLE",
        message: joint.coupling ? `"${name}" follows ${joint.coupling.joint}; give the lead joint instead.` : `"${name}" is ${joint.type}; it cannot move.`,
        joint: name,
      });
    }
    if (joints.indexOf(name) !== column) errors.push({ code: "TRAJECTORY_JOINTS", message: `"${name}" is listed twice.`, joint: name });
  });
  for (const j of movable) {
    if (!joints.includes(j.id)) warnings.push({ code: "TRAJECTORY_JOINT_HELD", message: `${j.id} is not in the trajectory: it is drawn at 0, the reference pose, for the whole motion.`, joint: j.id });
  }
  const points = Array.isArray(raw.points) ? raw.points : null;
  if (!points || points.length < 2) errors.push({ code: "TRAJECTORY_POINTS", message: "points must hold at least two samples." });
  if (points && points.length > MAX_POINTS) {
    return { ok: false, errors: [...errors, { code: "TRAJECTORY_TOO_LONG", message: `${points.length} samples; this page holds at most ${MAX_POINTS}. Split the file or use the local service.` }] };
  }
  const t: number[] = [];
  const q: number[][] = [];
  (points ?? []).forEach((p, i) => {
    const stamp = isObject(p) ? p.t : undefined;
    const values = isObject(p) ? p.positions : undefined;
    if (typeof stamp !== "number" || !Number.isFinite(stamp)) {
      errors.push({ code: "TRAJECTORY_TIMESTAMP", message: `Sample ${i}: the time stamp ${JSON.stringify(stamp)} is not a finite number.`, sample: i });
    } else if (t.length && stamp * (time || 1) <= t[t.length - 1]) {
      errors.push({ code: "TRAJECTORY_TIMESTAMP", message: `Sample ${i}: t = ${stamp} is not later than the sample before; samples are never re-sorted.`, sample: i });
    }
    t.push(typeof stamp === "number" ? stamp * (time || 1) : NaN);
    if (!Array.isArray(values) || values.length !== joints.length) {
      errors.push({ code: "TRAJECTORY_ROW", message: `Sample ${i}: positions must hold ${joints.length} values, one per joint name.`, sample: i });
      q.push([]);
      return;
    }
    const bad = values.findIndex((v) => typeof v !== "number" || !Number.isFinite(v));
    if (bad >= 0) errors.push({ code: "TRAJECTORY_ROW", message: `Sample ${i}: the value for ${joints[bad]} is not a finite number.`, sample: i, joint: joints[bad] });
    q.push(
      values.map((v, k) => {
        const joint = all.find((j) => j.id === joints[k]);
        return (v as number) * (joint?.type === "prismatic" ? length || 1 : angle || 1);
      }),
    );
  });
  let recorded: Trajectory["recorded"];
  if (raw.tcp !== undefined) {
    const tcp = isObject(raw.tcp) ? raw.tcp : {};
    const frame = String(tcp.frame ?? "");
    const positions = Array.isArray(tcp.positions) ? tcp.positions : [];
    const origin = String(tcp.origin ?? "");
    if (!(d.frames ?? []).some((f) => f.id === frame) && !(d.links ?? []).some((l) => l.id === frame)) {
      errors.push({ code: "TRAJECTORY_TCP", message: `tcp.frame "${frame}" is not a frame or link of ${d.id}.` });
    }
    if (!["independent_measurement", "controller_derived", "model_derived"].includes(origin)) {
      errors.push({ code: "TRAJECTORY_TCP", message: "tcp.origin must say where the positions come from: independent_measurement, controller_derived or model_derived." });
    }
    if (positions.length !== (points ?? []).length) {
      errors.push({ code: "TRAJECTORY_TCP", message: `tcp.positions must hold one position per sample (${(points ?? []).length}).` });
    }
    const out: Vector3[] = [];
    positions.forEach((p, i) => {
      if (!Array.isArray(p) || p.length !== 3 || p.some((v) => typeof v !== "number" || !Number.isFinite(v))) {
        errors.push({ code: "TRAJECTORY_TCP", message: `Sample ${i}: the recorded TCP must be three finite numbers.`, sample: i });
        out.push([NaN, NaN, NaN]);
      } else out.push(p.map((v) => v * (length || 1)) as Vector3);
    });
    recorded = { frame, origin, positions: out };
  }
  if (errors.length) return { ok: false, errors };
  return {
    ok: true,
    trajectory: { name: typeof raw.name === "string" ? raw.name : "trajectory", joints, interpolation, frame: d.root!, t, q, recorded },
    warnings,
  };
}

/** The sample at or just before a time, by bisection. */
export function sampleBefore(tr: Trajectory, time: number): number {
  let lo = 0;
  let hi = tr.t.length - 1;
  if (time <= tr.t[0]) return 0;
  if (time >= tr.t[hi]) return hi;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (tr.t[mid] <= time) lo = mid;
    else hi = mid;
  }
  return lo;
}

/** Joint values at a time, by the file's interpolation policy; exact at every sample. */
export function valuesAt(tr: Trajectory, time: number): Record<string, number> {
  const i = sampleBefore(tr, time);
  const out: Record<string, number> = {};
  const next = Math.min(i + 1, tr.t.length - 1);
  const f = tr.interpolation === "linear" && next > i && time > tr.t[i] ? Math.min(1, (time - tr.t[i]) / (tr.t[next] - tr.t[i])) : 0;
  tr.joints.forEach((id, k) => (out[id] = f ? tr.q[i][k] + f * (tr.q[next][k] - tr.q[i][k]) : tr.q[i][k]));
  return out;
}

export const valuesOfSample = (tr: Trajectory, i: number): Record<string, number> => Object.fromEntries(tr.joints.map((id, k) => [id, tr.q[i][k]]));

export interface Finding {
  code: string;
  level: "fail" | "warning";
  sample: number;
  /** Samples it lasts, from sample on. */
  span: number;
  joint?: string;
  message: string;
}

export interface Settings {
  target: string;
  rows: TaskRow[];
  characteristicLength: number;
  threshold: number;
}

export interface Analysis {
  /** Indices of the samples looked at: every one, or every k-th and the last. */
  samples: number[];
  stride: number;
  /** Per analysed sample. */
  tcp: (Vector3 | null)[];
  inverseCondition: (number | null)[];
  findings: Finding[];
  /** What was not checked, in words, for the page to show. */
  notChecked: string[];
}

/** Indices of the samples the checks look at: all, or an even spread with both ends. */
export function analysedSamples(count: number, max = MAX_ANALYSED): { samples: number[]; stride: number } {
  const stride = Math.max(1, Math.ceil(count / max));
  const samples: number[] = [];
  for (let i = 0; i < count; i += stride) samples.push(i);
  if (samples[samples.length - 1] !== count - 1) samples.push(count - 1);
  return { samples, stride };
}

export class Cancelled extends Error {
  constructor() {
    super("cancelled");
    this.name = "AbortError";
  }
}

const pause = () => new Promise<void>((resolve) => setTimeout(resolve, 0));
const CHUNK = 100;

/** Runs of consecutive analysed samples where a test holds, as [first, last] positions. */
function runs(flags: boolean[]): [number, number][] {
  const out: [number, number][] = [];
  let start = -1;
  flags.forEach((f, i) => {
    if (f && start < 0) start = i;
    if (!f && start >= 0) {
      out.push([start, i - 1]);
      start = -1;
    }
  });
  if (start >= 0) out.push([start, flags.length - 1]);
  return out;
}

/**
 * Check a trajectory against a definition. It yields to the page every few samples and stops
 * with Cancelled as soon as the signal is aborted, so that a newer request is never overwritten
 * by an older one.
 */
export async function analyse(d: RobotDefinition, tr: Trajectory, s: Settings, signal?: AbortSignal, onProgress?: (done: number, total: number) => void): Promise<Analysis> {
  const check = () => {
    if (signal?.aborted) throw new Cancelled();
  };
  const { samples, stride } = analysedSamples(tr.t.length);
  const tcp: (Vector3 | null)[] = [];
  const inverseCondition: (number | null)[] = [];
  const findings: Finding[] = [];
  const notChecked: string[] = [];
  if (stride > 1) notChecked.push(`Every ${stride}th of ${tr.t.length} samples is checked, and the last; the samples between are not.`);
  notChecked.push(`Between samples nothing is checked: the motion there is ${tr.interpolation === "linear" ? "a straight line in joint space" : "held at the sample before"}, as the file says.`);
  for (let k = 0; k < samples.length; k++) {
    if (k % CHUNK === 0) {
      check();
      onProgress?.(k, samples.length);
      await pause();
      check();
    }
    const values = valuesOfSample(tr, samples[k]);
    const pose = poseOf(d, s.target, values);
    tcp.push(pose ? positionOf(pose) : null);
    const j = pose ? jacobian(d, s.target, values) : null;
    inverseCondition.push(j && j.joints.length ? conditioning(j, s.rows, s.characteristicLength, s.threshold).inverseCondition : null);
  }
  check();
  // Joint limits, at every sample (cheap), as runs.
  const joints = d.joints ?? [];
  tr.joints.forEach((id, c) => {
    const limit = joints.find((j) => j.id === id)?.limit;
    const lower = limit?.lower;
    const upper = limit?.upper;
    if (lower == null && upper == null) notChecked.push(`${id} has no position limits in the definition: its travel is not checked.`);
    const out = tr.q.map((row) => (lower != null && row[c] < lower - 1e-12) || (upper != null && row[c] > upper + 1e-12));
    for (const [a, b] of runs(out)) {
      const v = tr.q[a][c];
      const side = upper != null && v > upper ? `above its upper limit ${upper}` : `below its lower limit ${lower}`;
      findings.push({ code: "TRAJECTORY_LIMIT", level: "fail", sample: a, span: b - a + 1, joint: id, message: `${id} is ${side} from sample ${a} (t = ${tr.t[a].toFixed(3)} s) for ${b - a + 1} sample${b > a ? "s" : ""}.` });
    }
    if (limit?.velocity != null) {
      const v = limit.velocity;
      for (let i = 1; i < tr.t.length; i++) {
        const speed = Math.abs(tr.q[i][c] - tr.q[i - 1][c]) / (tr.t[i] - tr.t[i - 1]);
        if (speed > v * (1 + 1e-9)) {
          findings.push({ code: "TRAJECTORY_VELOCITY", level: "fail", sample: i, span: 1, joint: id, message: `${id} jumps between samples ${i - 1} and ${i}: ${speed.toPrecision(3)} per second, over its velocity limit ${v}.` });
          break;
        }
      }
    } else notChecked.push(`${id} has no velocity limit: jumps between samples are not checked.`);
  });
  // Near singular poses, as runs of analysed samples, pointing to the worst one.
  for (const [a, b] of runs(inverseCondition.map((c) => c !== null && c < s.threshold))) {
    let worst = a;
    for (let k = a; k <= b; k++) if ((inverseCondition[k] ?? 1) < (inverseCondition[worst] ?? 1)) worst = k;
    findings.push({
      code: "TRAJECTORY_NEAR_SINGULAR",
      level: "warning",
      sample: samples[worst],
      span: samples[b] - samples[a] + 1,
      message: `Near singular from sample ${samples[a]} to ${samples[b]}: the lowest inverse condition, ${(inverseCondition[worst] ?? 0).toPrecision(2)}, is at sample ${samples[worst]} (t = ${tr.t[samples[worst]].toFixed(3)} s).`,
    });
  }
  if (tcp.some((p) => p === null)) notChecked.push(`${s.target} cannot be placed at some samples: an origin or transform on the way is unknown.`);
  // A recorded TCP that the model does not follow, and whether one reversed axis explains it.
  if (tr.recorded) {
    const rec = tr.recorded;
    const error = (def: RobotDefinition, i: number) => {
      const pose = poseOf(def, rec.frame, valuesOfSample(tr, i));
      if (!pose) return Infinity;
      const p = positionOf(pose);
      const r = rec.positions[i];
      return Math.hypot(p[0] - r[0], p[1] - r[1], p[2] - r[2]);
    };
    const first = samples.find((i) => error(d, i) > TCP_TOLERANCE_M);
    if (first !== undefined) {
      check();
      const explains = movableJoints(d)
        .filter((j) => j.axis)
        .map((j) => j.id)
        .filter((id) => {
          const flipped = withAxisFlipped(d, id);
          return samples.every((i) => error(flipped, i) <= TCP_TOLERANCE_M);
        });
      findings.push({
        code: "TRAJECTORY_TCP_MISMATCH",
        level: "fail",
        sample: first,
        span: 1,
        joint: explains.length === 1 ? explains[0] : undefined,
        message:
          `From sample ${first} (t = ${tr.t[first].toFixed(3)} s) the recorded ${rec.frame} (${rec.origin.replace("_", " ")}) is ${(error(d, first) * 1000).toFixed(1)} mm from the model's.` +
          (explains.length === 1 ? ` Turning ${explains[0]}'s axis around matches every checked sample within ${TCP_TOLERANCE_M * 1000} mm: the axis looks reversed.` : explains.length ? "" : " No single reversed axis explains it."),
      });
    }
  }
  onProgress?.(samples.length, samples.length);
  findings.sort((a, b) => a.sample - b.sample);
  return { samples, stride, tcp, inverseCondition, findings, notChecked };
}

export { NEAR_SINGULAR };
