/**
 * Physical properties and gripper behaviour in the Robot Designer (#303): what the overlays draw
 * and what the inspector checks. Pure: no React, no rendering.
 *
 * Conventions (as URDF and rdsa.contracts.definition): the inertia tensor is about the centre of
 * mass, in the axes of `center_of_mass`, in kg m^2; the centre of mass is placed in the link frame.
 * An absent value is unknown, never zero: a measured 0 kg is kept apart from no mass at all.
 */
import * as THREE from "three";
import type { Diagnostic } from "./assemblySpec";
import { commandValues, GripperError, type GripperCommand } from "./gripper";
import { matrixOf, place } from "./designerScene";
import type { Link, RobotDefinition } from "./robotDefinition";

type Tensor = NonNullable<NonNullable<Link["inertial"]>["inertia"]>;

/** Relative tolerance of the triangle inequality of principal moments. */
export const TRIANGLE_TOLERANCE = 1e-9;
/** Pad-to-pad distance against the command (m): a larger gap is a contradiction. */
export const APERTURE_TOLERANCE_M = 1e-6;

const problem = (code: string, message: string, path: string, next_action: string, severity: Diagnostic["severity"] = "error"): Diagnostic => ({
  code,
  severity,
  message,
  path,
  next_action,
});

// Inertia -------------------------------------------------------------------------------------

export interface Principal {
  /** The principal moments, kg m^2, in the order of the axes. */
  moments: [number, number, number];
  /** Columns are the principal axes, in the axes of the centre-of-mass frame (right-handed). */
  axes: THREE.Matrix3;
}

/** The eigenvalues and eigenvectors of the symmetric tensor (Jacobi rotations). */
export function principal(t: Tensor): Principal {
  const a = [
    [t.ixx, t.ixy, t.ixz],
    [t.ixy, t.iyy, t.iyz],
    [t.ixz, t.iyz, t.izz],
  ];
  const v = [
    [1, 0, 0],
    [0, 1, 0],
    [0, 0, 1],
  ];
  for (let sweep = 0; sweep < 50; sweep++) {
    const off = Math.abs(a[0][1]) + Math.abs(a[0][2]) + Math.abs(a[1][2]);
    if (off < 1e-300 || off <= 1e-15 * (Math.abs(a[0][0]) + Math.abs(a[1][1]) + Math.abs(a[2][2]))) break;
    for (const [p, q] of [
      [0, 1],
      [0, 2],
      [1, 2],
    ] as const) {
      if (a[p][q] === 0) continue;
      const theta = (a[q][q] - a[p][p]) / (2 * a[p][q]);
      const tan = Math.sign(theta || 1) / (Math.abs(theta) + Math.sqrt(theta * theta + 1));
      const c = 1 / Math.sqrt(tan * tan + 1);
      const s = tan * c;
      for (let k = 0; k < 3; k++) {
        const akp = a[k][p];
        const akq = a[k][q];
        a[k][p] = c * akp - s * akq;
        a[k][q] = s * akp + c * akq;
      }
      for (let k = 0; k < 3; k++) {
        const apk = a[p][k];
        const aqk = a[q][k];
        a[p][k] = c * apk - s * aqk;
        a[q][k] = s * apk + c * aqk;
      }
      for (let k = 0; k < 3; k++) {
        const vkp = v[k][p];
        const vkq = v[k][q];
        v[k][p] = c * vkp - s * vkq;
        v[k][q] = s * vkp + c * vkq;
      }
    }
  }
  const axes = new THREE.Matrix3().set(v[0][0], v[0][1], v[0][2], v[1][0], v[1][1], v[1][2], v[2][0], v[2][1], v[2][2]);
  if (axes.determinant() < 0) {
    // A right-handed set: flip the third axis (its moment stays).
    const e = axes.elements;
    e[6] = -e[6];
    e[7] = -e[7];
    e[8] = -e[8];
  }
  return { moments: [a[0][0], a[1][1], a[2][2]], axes };
}

export interface InertiaCheck {
  diagnostics: Diagnostic[];
  principal: Principal | null;
  /** Semi-axes (m) of the uniform solid ellipsoid with this mass and inertia, if it is physical. */
  ellipsoid: [number, number, number] | null;
}

/**
 * Whether a link's inertia can be a body's. A tensor whose principal moments are not all positive
 * or break the triangle inequality gets a diagnostic, and no ellipsoid is drawn for it.
 */
export function checkInertia(link: Link, index: number): InertiaCheck {
  const where = `links[${index}].inertial`;
  const it = link.inertial;
  const out: InertiaCheck = { diagnostics: [], principal: null, ellipsoid: null };
  if (!it?.inertia) return out;
  const p = principal(it.inertia);
  out.principal = p;
  const [a, b, c] = p.moments;
  const scale = Math.max(Math.abs(a), Math.abs(b), Math.abs(c), Number.MIN_VALUE);
  if (Math.min(a, b, c) <= 0) {
    out.diagnostics.push(
      problem(
        "DESIGNER_INERTIA_NOT_POSITIVE",
        `the principal moments of ${link.id} (${p.moments.map((m) => m.toPrecision(4)).join(", ")} kg m^2) are not all positive`,
        `${where}.inertia`,
        "Check the signs of the products of inertia and the unit (kg m^2).",
      ),
    );
    return out;
  }
  const slack = TRIANGLE_TOLERANCE * scale;
  if (a + b < c - slack || a + c < b - slack || b + c < a - slack) {
    out.diagnostics.push(
      problem(
        "DESIGNER_INERTIA_TRIANGLE",
        `the principal moments of ${link.id} break the triangle inequality: no body has them`,
        `${where}.inertia`,
        "Check that the tensor is about the centre of mass and in kg m^2.",
      ),
    );
    return out;
  }
  if (it.mass_kg != null && it.mass_kg > 0) {
    const k = 5 / (2 * it.mass_kg);
    out.ellipsoid = [Math.sqrt(Math.max(0, k * (b + c - a))), Math.sqrt(Math.max(0, k * (a + c - b))), Math.sqrt(Math.max(0, k * (a + b - c)))];
  }
  return out;
}

/** Diagnostics of every link's mass and inertia that this page can check. */
export function checkPhysical(d: RobotDefinition): Diagnostic[] {
  const out: Diagnostic[] = [];
  (d.links ?? []).forEach((link, i) => {
    const it = link.inertial;
    out.push(...checkInertia(link, i).diagnostics);
    if (it?.mass_kg === 0 && it.inertia && Object.values(it.inertia).some((v) => v !== 0))
      out.push(
        problem(
          "DESIGNER_MASSLESS_WITH_INERTIA",
          `${link.id} has a mass of 0 kg but an inertia`,
          `links[${i}].inertial.mass_kg`,
          "Give the mass, or clear the inertia of a massless frame.",
        ),
      );
    if (it?.mass_kg != null && it.mass_kg > 0 && !it.inertia)
      out.push(
        problem(
          "DESIGNER_MASS_WITHOUT_INERTIA",
          `${link.id} has a mass but no inertia`,
          `links[${i}].inertial.inertia`,
          "Give the tensor about the centre of mass, or estimate it from the collision shape and say so.",
          "warning",
        ),
      );
  });
  return out;
}

/** The centre-of-mass frame of a link in the root frame, where the link is placed. */
export function inertialPose(d: RobotDefinition, linkId: string, values: Record<string, number> = {}): THREE.Matrix4 | null {
  const link = (d.links ?? []).find((l) => l.id === linkId);
  const at = place(d, values).links.get(linkId);
  if (!link?.inertial?.center_of_mass || !at) return null;
  return at.clone().multiply(matrixOf(link.inertial.center_of_mass));
}

// Overrides -----------------------------------------------------------------------------------

/** Where the page keeps a value a user replaced, with its trace, so it can be put back. */
export const OVERRIDES = "rdsa.designer.overrides";

export interface Override {
  value: unknown;
  trace: Record<string, unknown> | null;
  /** The definition had no extensions object before this value was replaced. */
  bare?: true;
}

type WithExtensions = RobotDefinition & { extensions?: Record<string, unknown> };

export function overridesOf(d: RobotDefinition): Record<string, Override> {
  return ((d as WithExtensions).extensions?.[OVERRIDES] as Record<string, Override> | undefined) ?? {};
}

/**
 * Keep the value and trace at ``key`` before a user replaces it, unless one is kept already (the
 * first source stays the one to go back to). Only a value that had a source other than the user
 * is kept.
 */
export function keepPrior(before: RobotDefinition, after: RobotDefinition, key: string, value: unknown): RobotDefinition {
  const trace = before.provenance?.[key] as Record<string, unknown> | undefined;
  if (value === undefined || !trace || trace.provenance === "user" || overridesOf(before)[key]) return after;
  const next = JSON.parse(JSON.stringify(after)) as WithExtensions;
  next.extensions = { ...(next.extensions ?? {}), [OVERRIDES]: { ...overridesOf(after), [key]: { value, trace, ...(before.extensions ? {} : { bare: true }) } } };
  return next;
}

/** Put back the value and trace a user replaced. Nothing else changes. */
export function revertOverride(d: RobotDefinition, key: string, write: (d: RobotDefinition, value: unknown) => RobotDefinition): RobotDefinition {
  const kept = overridesOf(d)[key];
  if (!kept) return d;
  const next = JSON.parse(JSON.stringify(write(d, kept.value))) as WithExtensions;
  next.provenance = { ...(next.provenance ?? {}) };
  if (kept.trace) next.provenance[key] = kept.trace as never;
  else delete next.provenance[key];
  const rest = { ...overridesOf(next) };
  delete rest[key];
  const extensions = { ...(next.extensions ?? {}) };
  if (Object.keys(rest).length) extensions[OVERRIDES] = rest;
  else delete extensions[OVERRIDES];
  // Back to exactly what was there: an empty extensions object stays unless there was none.
  if (Object.keys(extensions).length || !kept.bare) next.extensions = extensions;
  else delete next.extensions;
  return next;
}

// Grippers ------------------------------------------------------------------------------------

type WithTool = RobotDefinition & {
  end_effector?: { type?: string; command?: GripperCommand; contacts?: string[] };
};

export interface Aperture {
  command: number;
  unit: "m" | "rad";
  /** Every joint's value, the coupled ones included. */
  values: Record<string, number>;
  /** Distance between the first two contact pads (m), where both are placed. */
  padDistance: number | null;
  /** At the closed or the open end of the range. */
  saturated: "closed" | "open" | null;
  diagnostics: Diagnostic[];
}

export function gripperOf(d: RobotDefinition): GripperCommand | null {
  return (d as WithTool).end_effector?.command ?? null;
}

/**
 * The gripper at a command: its joint values, the pad-to-pad distance and what contradicts. An
 * aperture command must be the distance between the pads; a gap that grows the other way means
 * the jaws are inverted.
 */
export function aperture(d: RobotDefinition, command: number): Aperture {
  const spec = gripperOf(d);
  const tool = (d as WithTool).end_effector;
  const unit = spec?.kind === "angle" ? "rad" : "m";
  const out: Aperture = { command, unit, values: {}, padDistance: null, saturated: null, diagnostics: [] };
  try {
    out.values = valuesWithCouplings(d, commandValues(d as never, command));
  } catch (e) {
    if (e instanceof GripperError) {
      out.diagnostics.push(e.diagnostic);
      return out;
    }
    throw e;
  }
  if (spec?.closed != null && spec.open != null) {
    const span = Math.abs(spec.open - spec.closed) || 1;
    if (Math.abs(command - spec.closed) <= 1e-9 * span) out.saturated = "closed";
    else if (Math.abs(command - spec.open) <= 1e-9 * span) out.saturated = "open";
  }
  const pads = tool?.contacts ?? [];
  if (pads.length < 2) {
    out.diagnostics.push(problem("DESIGNER_NO_CONTACT_PADS", "the gripper names fewer than two contact pads", "end_effector.contacts", "Add frames of role contact on each jaw and list them.", "warning"));
    return out;
  }
  const here = padsAt(d, pads[0], pads[1], out.values);
  out.padDistance = here && here[0].distanceTo(here[1]);
  if (!here || out.padDistance === null) {
    out.diagnostics.push(problem("DESIGNER_PAD_UNPLACED", "a contact pad has no known place", "end_effector.contacts", "Give both pad frames a transform.", "warning"));
    return out;
  }
  if (spec?.kind !== "aperture" || spec.closed == null || spec.open == null) return out;
  // Signed along the line between the pads when closed: opening must move them apart on it.
  const closed = padsAt(d, pads[0], pads[1], valuesWithCouplings(d, commandValues(d as never, spec.closed)));
  const open = padsAt(d, pads[0], pads[1], valuesWithCouplings(d, commandValues(d as never, spec.open)));
  if (closed && open) {
    const line = closed[1].clone().sub(closed[0]);
    if (line.length() > 1e-9) {
      line.normalize();
      const gap = (p: [THREE.Vector3, THREE.Vector3]) => p[1].clone().sub(p[0]).dot(line);
      if (gap(open) < gap(closed) === spec.open > spec.closed) {
        out.diagnostics.push(
          problem(
            "DESIGNER_JAWS_INVERTED",
            `the pads close as the command opens: ${(gap(closed) * 1000).toFixed(2)} mm at ${spec.closed}, ${(gap(open) * 1000).toFixed(2)} mm at ${spec.open}`,
            "end_effector.command",
            "Flip the axis or the coupling multiplier of the finger joints.",
          ),
        );
        return out;
      }
    }
  }
  if (Math.abs(out.padDistance - command) > APERTURE_TOLERANCE_M)
    out.diagnostics.push(
      problem(
        "DESIGNER_APERTURE_MISMATCH",
        `the pads are ${(out.padDistance * 1000).toFixed(3)} mm apart at a command of ${(command * 1000).toFixed(3)} mm`,
        "end_effector.command",
        "Check per_finger, the finger axes and the pad frames.",
      ),
    );
  return out;
}

/** Joint values with every coupled joint following its lead, as place() moves them. */
function valuesWithCouplings(d: RobotDefinition, given: Record<string, number>): Record<string, number> {
  const out: Record<string, number> = { ...given };
  const valueOf = (id: string, depth = 0): number => {
    const j = (d.joints ?? []).find((x) => x.id === id);
    if (j?.coupling && depth < 16) return j.coupling.multiplier * valueOf(j.coupling.joint, depth + 1) + (j.coupling.offset ?? 0);
    return given[id] ?? 0;
  };
  for (const j of d.joints ?? []) if (j.type !== "fixed") out[j.id] = valueOf(j.id);
  return out;
}

function padsAt(d: RobotDefinition, a: string, b: string, values: Record<string, number>): [THREE.Vector3, THREE.Vector3] | null {
  const placed = place(d, values).links;
  const at = (id: string) => {
    const frame = (d.frames ?? []).find((f) => f.id === id);
    const link = frame && placed.get(frame.link);
    if (!frame?.transform || !link) return null;
    return new THREE.Vector3().setFromMatrixPosition(link.clone().multiply(matrixOf(frame.transform)));
  };
  const pa = at(a);
  const pb = at(b);
  return pa && pb ? [pa, pb] : null;
}

// Status of a value ---------------------------------------------------------------------------

/** How a value was found, as its trace says it (provenance and confidence, as rdsa.contracts.model). */
export const STATUS_TRACE: Record<string, { provenance: string; confidence?: string }> = {
  user: { provenance: "user" },
  measured: { provenance: "user", confidence: "measured" },
  sourced: { provenance: "sourced" },
  derived: { provenance: "derived" },
  estimated: { provenance: "estimated" },
};

/** The definition with the status of a traced value changed; its source, formula and note stay. */
export function withStatus(d: RobotDefinition, key: string, status: string): RobotDefinition {
  const set = STATUS_TRACE[status];
  if (!set) throw new Error(`no status ${status}`);
  const next = JSON.parse(JSON.stringify(d)) as RobotDefinition;
  const old = { ...((next.provenance?.[key] as Record<string, unknown> | undefined) ?? {}) };
  delete old.confidence;
  next.provenance = { ...(next.provenance ?? {}), [key]: { ...old, ...set } as never };
  return next;
}
