/**
 * Joint-axis and mounting candidates in the Robot Designer (#309). The suggestions are the
 * rdsa.axis-suggestions JSON of rdsa/rdsa/geometry/axes.py, which the MCP tool
 * suggest_joint_axes returns; the browser fits nothing itself. These are the same preview and
 * confirmation rules as axes.preview() and axes.confirm(): __tests__/axisCases.json holds their
 * cases, written by rdsa/test/test_axes.py, and __tests__/axisCandidates.test.ts runs them here.
 *
 * A candidate is evidence, never a joint: it reaches the definition only through accept(), with
 * the engineer's type, parent, sign and zero pose. Effort, velocity and limits are never taken
 * from geometry.
 */
import * as THREE from "three";
import { findEntity } from "./designerModel";
import { matrixOf } from "./designerScene";
import { axisFrom, pointInParent } from "./frameEdit";
import type { Joint, RobotDefinition, Transform, Vector3 } from "./robotDefinition";

export const SCHEMA = "rdsa.axis-suggestions";
/** Joint extensions key of axes.AXIS_EVIDENCE. */
export const AXIS_EVIDENCE = "rdsa.axis_evidence";

export interface AxisFeature {
  id: string;
  body: string;
  kind: "cylinder" | "plane";
  source: "mesh_fit" | "analytic";
  origin: Vector3;
  direction: Vector3;
  radius_m?: number | null;
  bore?: boolean | null;
  extent_m?: [number, number] | null;
  arc_rad?: number | null;
  residual_m?: number;
}
export interface AxisCandidate {
  id: string;
  kind: "revolute" | "fixed" | "mount";
  status: "suggested" | "needs_selection" | "fixed_evidence";
  bodies: [string, string];
  parent_options: string[];
  origin: Vector3;
  direction: Vector3;
  features: string[];
  angle_error_rad: number;
  offset_error_m: number;
  support_m: number;
  alternatives: string[];
  reason: string;
}
export interface AxisDiagnostic {
  code: string;
  message: string;
  next_action?: string | null;
  entity?: string | null;
  expected?: unknown;
}
export interface AxisSuggestions {
  schema: typeof SCHEMA;
  version: string;
  algorithm: string;
  bodies: Record<string, string>;
  features: AxisFeature[];
  candidates: AxisCandidate[];
  abstentions: AxisDiagnostic[];
}

export class AxisError extends Error {
  constructor(readonly diagnostic: AxisDiagnostic) {
    super(`${diagnostic.code}: ${diagnostic.message}`);
  }
}

/** A file's text as suggestions, or an AxisError that says what is wrong with it. */
export function parseSuggestions(text: string): AxisSuggestions {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    throw new AxisError({ code: "AXIS_INPUT_INVALID", message: "the file is not JSON", next_action: "Open the JSON that suggest_joint_axes returned." });
  }
  const s = (data as { suggestions?: unknown }).suggestions ?? data; // the MCP reply or the bare object
  const o = s as Partial<AxisSuggestions>;
  if (o?.schema !== SCHEMA || !Array.isArray(o.candidates) || !Array.isArray(o.features)) {
    throw new AxisError({ code: "AXIS_INPUT_INVALID", message: `the file is not ${SCHEMA}`, next_action: "Open the JSON that suggest_joint_axes returned." });
  }
  return { ...o, abstentions: o.abstentions ?? [] } as AxisSuggestions;
}

/** The candidates between a joint's parent and child links, or every one when none fits. */
export function forJoint(s: AxisSuggestions, joint: Pick<Joint, "parent" | "child">): AxisCandidate[] {
  return s.candidates.filter((c) => c.bodies.includes(joint.parent) && c.bodies.includes(joint.child) && joint.parent !== joint.child);
}

/** A 3x3 turn about a unit axis (Rodrigues), as axes._rotation. */
function rotation(axis: Vector3, angle: number): number[][] {
  const [x, y, z] = axis;
  const c = Math.cos(angle);
  const s = Math.sin(angle);
  const t = 1 - c;
  return [
    [t * x * x + c, t * x * y - s * z, t * x * z + s * y],
    [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
    [t * x * z - s * y, t * y * z + s * x, t * z * z + c],
  ];
}

/** Where the child would go if turned by angle about the candidate's axis: a 4x4, row major. */
export function previewMatrix(c: AxisCandidate, angle: number, sign = 1): number[][] {
  if (c.kind !== "revolute") throw new AxisError({ code: "AXIS_NOT_MOVABLE", entity: c.id, message: `a ${c.kind} candidate does not move`, next_action: "Preview a revolute candidate." });
  const r = rotation(c.direction, sign * angle);
  const p = c.origin;
  const t = [0, 1, 2].map((i) => p[i] - (r[i][0] * p[0] + r[i][1] * p[1] + r[i][2] * p[2]));
  return [[...r[0], t[0]], [...r[1], t[1]], [...r[2], t[2]], [0, 0, 0, 1]];
}

export interface Answers {
  joint_type?: string | null;
  parent?: string | null;
  child?: string | null;
  sign?: number | null;
  zero_at_reference?: boolean | null;
  lower?: number | null;
  upper?: number | null;
}

/** The engineer's answers checked as axes.confirm() checks them; throws the same diagnostics. */
export function check(c: AxisCandidate | undefined, id: string, a: Answers): void {
  if (!c) throw new AxisError({ code: "AXIS_CANDIDATE_STALE", entity: id, message: "this candidate is not among the current suggestions", next_action: "Suggest the axes again; a changed geometry gives new ids." });
  const given = (v: unknown) => v !== null && v !== undefined;
  const missing = (
    [
      ["joint_type", a.joint_type],
      ["parent", a.parent],
      ["child", a.child],
      ["sign", a.sign],
      ["zero_at_reference", a.zero_at_reference],
    ] as const
  )
    .filter(([, v]) => !given(v))
    .map(([n]) => n as string);
  if (a.joint_type === "revolute") missing.push(...(["lower", "upper"] as const).filter((n) => !given(a[n])));
  if (missing.length) {
    throw new AxisError({ code: "AXIS_CONFIRMATION_INCOMPLETE", entity: c.id, message: `a joint needs the engineer's answers: ${missing.join(", ")}`, expected: missing, next_action: "Answer each one; none is taken from the geometry." });
  }
  const problems: string[] = [];
  const bodies = new Set(c.bodies);
  if (!(bodies.size === new Set([a.parent, a.child]).size && bodies.has(a.parent!) && bodies.has(a.child!))) {
    problems.push(`parent and child must be the candidate's bodies ['${c.bodies[0]}', '${c.bodies[1]}']`);
  }
  if (!["revolute", "continuous", "fixed"].includes(a.joint_type!)) problems.push(`a ${c.kind} axis cannot be a ${a.joint_type} joint`);
  if (c.kind !== "revolute" && a.joint_type !== "fixed") problems.push(`the evidence is ${c.status}: only a fixed joint follows from it`);
  if (a.sign !== 1 && a.sign !== -1) problems.push("sign is 1 or -1");
  if (a.zero_at_reference !== true) problems.push("only the imported pose can be the zero here; move the parts in CAD and import again for another");
  if (problems.length) throw new AxisError({ code: "AXIS_CONFIRMATION_INVALID", entity: c.id, message: problems.join("; "), next_action: "Correct the answers." });
}

/** The joint of axes.confirm(): origin and axis with the parent frame at parentOrigin, unturned. */
export function confirmJoint(s: AxisSuggestions, id: string, jointId: string, a: Answers, parentOrigin: Vector3 = [0, 0, 0]): Joint & { extensions: Record<string, unknown> } {
  const c = s.candidates.find((x) => x.id === id);
  check(c, id, a);
  const found = c!;
  const type = a.joint_type!;
  return {
    id: jointId,
    type,
    parent: a.parent!,
    child: a.child!,
    origin: { translation_m: [0, 1, 2].map((k) => found.origin[k] - parentOrigin[k]) as Vector3, rpy_rad: [0, 0, 0] },
    ...(type === "fixed" ? {} : { axis: found.direction.map((v) => a.sign! * v) as Vector3 }),
    ...(type === "revolute" ? { limit: { lower: a.lower!, upper: a.upper! } } : {}),
    extensions: { [AXIS_EVIDENCE]: { candidate: found.id, features: [...found.features], algorithm: s.algorithm } },
  };
}

const clean = (v: number) => Number(v.toPrecision(12)) + 0;

/** Move a stored transform by a shift in its own frame's coordinates. */
function shifted(t: Transform | undefined, by: THREE.Vector3): Transform {
  const base = t ?? { translation_m: [0, 0, 0] as Vector3 };
  return { ...base, translation_m: base.translation_m.map((v, i) => clean(v + by.getComponent(i))) as Vector3 };
}

/**
 * The definition with one joint placed on a candidate's axis, in any parent frame (frameEdit's
 * conversions). The child link's frame moves to the axis; what the child carries (geometry,
 * centre of mass, frames, joints below) is re-expressed so that it stays where it was. The
 * joint's turn (rpy) is kept, so only a shift is needed. For a trial, give no answers: the
 * provenance and evidence are written only when accepted.
 */
export function place(d: RobotDefinition, jointId: string, c: AxisCandidate, sign: number, type: string): RobotDefinition {
  const found = findEntity(d, jointId);
  if (found?.kind !== "joint") throw new AxisError({ code: "AXIS_INPUT_INVALID", entity: jointId, message: "select a joint first" });
  const joint = found.item as Joint;
  const before = joint.origin ?? { translation_m: [0, 0, 0] as Vector3, rpy_rad: [0, 0, 0] as Vector3 };
  const at = pointInParent(d, jointId, c.origin);
  const axis = type === "fixed" ? undefined : axisFrom(d, jointId, c.direction.map((v) => sign * v) as Vector3);
  // The child's old frame in its new one: R^-1 (t_old - t_new).
  const turn = new THREE.Matrix4().extractRotation(matrixOf(before));
  const by = new THREE.Vector3(...before.translation_m).sub(new THREE.Vector3(...at)).applyMatrix4(turn.invert());
  const next = JSON.parse(JSON.stringify(d)) as RobotDefinition;
  next.joints = (next.joints ?? []).map((j) => {
    if (j.id === jointId) {
      const placed: Joint = { ...j, type, origin: { ...before, translation_m: at } };
      if (axis) placed.axis = axis;
      else delete placed.axis;
      return placed;
    }
    return j.parent === joint.child ? { ...j, origin: shifted(j.origin, by) } : j;
  });
  next.links = (next.links ?? []).map((l) =>
    l.id !== joint.child
      ? l
      : {
          ...l,
          ...(l.geometry ? { geometry: l.geometry.map((g) => ({ ...g, origin: shifted(g.origin, by) })) } : {}),
          ...(l.inertial?.center_of_mass ? { inertial: { ...l.inertial, center_of_mass: shifted(l.inertial.center_of_mass, by) } } : {}),
        },
  );
  next.frames = (next.frames ?? []).map((f) => (f.link === joint.child ? { ...f, transform: shifted(f.transform, by) } : f));
  if (!d.frames) delete next.frames;
  return next;
}

/** The accepted candidate: place() with the answers checked and the evidence recorded. */
export function accept(d: RobotDefinition, s: AxisSuggestions, jointId: string, id: string, a: Answers): RobotDefinition {
  const c = s.candidates.find((x) => x.id === id);
  check(c, id, a);
  const next = place(d, jointId, c!, a.sign!, a.joint_type!);
  const joint = (next.joints ?? []).find((j) => j.id === jointId)! as Joint & { extensions?: Record<string, unknown> };
  joint.parent = a.parent!;
  joint.child = a.child!;
  if (a.joint_type === "revolute") joint.limit = { ...joint.limit, lower: a.lower!, upper: a.upper! };
  joint.extensions = { ...(joint.extensions ?? {}), [AXIS_EVIDENCE]: { candidate: c!.id, features: [...c!.features], algorithm: s.algorithm } };
  const source = `axis-suggestions:${c!.id}`;
  const trace = { provenance: "derived", source, note: "axis fitted to geometry, confirmed by the engineer" };
  next.provenance = { ...(next.provenance ?? {}), [`joints.${jointId}.origin`]: trace, [`joints.${jointId}.type`]: { provenance: "user" } };
  if (joint.axis) next.provenance[`joints.${jointId}.axis`] = trace;
  return next;
}

/** A candidate's line for the viewport: its two ends in the root frame, over its evidence. */
export function segment(s: AxisSuggestions, c: AxisCandidate): [Vector3, Vector3] {
  const along = (p: Vector3) => [0, 1, 2].reduce((sum, i) => sum + (p[i] - c.origin[i]) * c.direction[i], 0);
  const at = s.features.filter((f) => c.features.includes(f.id)).map((f) => along(f.origin));
  const mid = at.length ? at.reduce((a, b) => a + b, 0) / at.length : 0;
  const half = Math.max(c.support_m, 0.05) / 2 + 0.02;
  const end = (k: number) => c.origin.map((v, i) => v + (mid + k * half) * c.direction[i]) as Vector3;
  return [end(-1), end(1)];
}
