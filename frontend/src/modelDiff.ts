/**
 * The mechanical difference of two robot model revisions, as rdsa.changes writes it (#312,
 * schemas/model-diff-1.schema.json), and what the comparison view (#313) needs from it: the
 * changes grouped by category, the counterpart of each name, and the names that are not paired
 * for certain, which the view never overlays.
 */

export const DIFF_SCHEMA = "rdsa.model-diff";

export type Category = "physical" | "visual" | "representation" | "provenance" | "unknown" | "formatting";
export type Kind = "model" | "instance" | "link" | "joint" | "frame" | "inertial" | "geometry" | "extension";
export type Vector3 = [number, number, number];

export interface Change {
  code: string;
  category: Category;
  affects: string[];
  kind: Kind;
  /** The name in the baseline; in the candidate if added. */
  entity: string;
  renamed_to?: string | null;
  role?: string | null;
  field?: string | null;
  before?: unknown;
  after?: unknown;
  delta?: unknown;
  unit?: string | null;
  message: string;
}

export interface Match {
  kind: "link" | "joint" | "frame";
  before: string;
  after: string;
  by: "rename" | "entity" | "suggested";
  certain: boolean;
}

export interface Diagnostic {
  code: string;
  severity?: string;
  entity?: string | null;
  message: string;
  next_action?: string | null;
  observed?: unknown;
}

export interface PoseImpact {
  configuration: string;
  joints: Record<string, number>;
  frame: string;
  status: "unchanged" | "changed" | "unknown";
  before_xyz_m?: Vector3 | null;
  after_xyz_m?: Vector3 | null;
  before_quat?: [number, number, number, number] | null;
  after_quat?: [number, number, number, number] | null;
  delta_xyz_m?: Vector3 | null;
  distance_m?: number | null;
  angle_rad?: number | null;
  relative_to?: string | null;
  relative_delta_xyz_m?: Vector3 | null;
  relative_distance_m?: number | null;
  relative_angle_rad?: number | null;
  attributed_to?: { joint: string; code: string; field?: string | null } | null;
  diagnostics?: Diagnostic[];
}

export interface Tolerances {
  position_m: number;
  angle_rad: number;
  mass_kg: number;
  inertia_kg_m2: number;
  limit: number;
  scale: number;
  ratio: number;
}

export interface ModelDiff {
  schema: typeof DIFF_SCHEMA;
  version: string;
  before: { urdf_sha256?: string | null; model_revision?: string | null };
  after: { urdf_sha256?: string | null; model_revision?: string | null };
  tolerances: Tolerances;
  status: "equivalent" | "changed" | "unknown";
  complete: boolean;
  counts: Partial<Record<Category, number>>;
  matches: Match[];
  changes: Change[];
  poses: PoseImpact[];
  diagnostics: Diagnostic[];
  digest: string;
}

export class DiffError extends Error {}

/** A ModelDiff of schema version 1, or a DiffError that says what is wrong with the file. */
export function parseDiff(data: unknown): ModelDiff {
  const d = data as Partial<ModelDiff> | null;
  if (typeof d !== "object" || d === null || d.schema !== DIFF_SCHEMA)
    throw new DiffError(`This is not a model comparison: its schema is not ${DIFF_SCHEMA}. Write one with python3 -m rdsa.changes BEFORE.urdf AFTER.urdf.`);
  if (typeof d.version !== "string" || d.version.split(".")[0] !== "1")
    throw new DiffError(`This comparison has version ${String(d.version)}; this page reads version 1.`);
  for (const key of ["changes", "matches", "poses", "diagnostics"] as const)
    if (!Array.isArray(d[key])) throw new DiffError(`This comparison has no ${key} list.`);
  return d as ModelDiff;
}

/** The order of the groups: what changes the robot first, formatting last. */
export const GROUPS: { category: Category; title: string; note: string }[] = [
  { category: "physical", title: "Physical", note: "Kinematics, limits, dynamics or collision changed." },
  { category: "visual", title: "Visual", note: "Only what the robot looks like changed." },
  { category: "unknown", title: "Not compared", note: "Could not be compared, so not known to be the same." },
  { category: "representation", title: "Representation", note: "Written differently, the same robot." },
  { category: "provenance", title: "Provenance", note: "Where it came from changed, not the robot." },
  { category: "formatting", title: "Formatting", note: "Only the text changed." },
];

export interface Row {
  /** Stable within one diff: the index of the change. */
  key: string;
  change: Change;
  /** Its pair is a guess, so the view does not overlay it. */
  ambiguous: boolean;
}

export interface Group {
  category: Category;
  title: string;
  note: string;
  rows: Row[];
}

/** The changes in groups, in the order of GROUPS; a group with no change is left out. */
export function groupRows(diff: ModelDiff): Group[] {
  const unsure = ambiguousNames(diff);
  const rows: Row[] = diff.changes.map((change, i) => ({
    key: `c${i}`,
    change,
    ambiguous: unsure.before.has(change.entity) || unsure.after.has(change.renamed_to ?? change.entity),
  }));
  return GROUPS.map((g) => ({ ...g, rows: rows.filter((r) => r.change.category === g.category) })).filter((g) => g.rows.length);
}

/** Every row, in the order the groups show them: for the keyboard. */
export const flatRows = (groups: Group[]): Row[] => groups.flatMap((g) => g.rows);

/**
 * Names whose pairing is not certain: a suggested match, or one that LINK_MATCH_UNCERTAIN
 * names. Neither side of such a name is overlaid on the other.
 */
export function ambiguousNames(diff: ModelDiff): { before: Set<string>; after: Set<string> } {
  const before = new Set<string>();
  const after = new Set<string>();
  for (const m of diff.matches) {
    if (m.certain) continue;
    before.add(m.before);
    after.add(m.after);
  }
  for (const d of diff.diagnostics) {
    if (d.code !== "LINK_MATCH_UNCERTAIN") continue;
    for (const name of (d.entity ?? "").split(",").map((s) => s.trim()).filter(Boolean)) before.add(name);
    if (Array.isArray(d.observed)) for (const name of d.observed) if (typeof name === "string") after.add(name);
  }
  return { before, after };
}

/** The candidate's name for a baseline name: a certain match, or the same name. */
export function counterpart(diff: ModelDiff, name: string): string | null {
  const m = diff.matches.find((x) => x.before === name);
  if (m) return m.certain ? m.after : null;
  return ambiguousNames(diff).before.has(name) ? null : name;
}

/** Which geometry a change is about: collision, visual, or none in particular. */
export function roleOf(change: Change): "collision" | "visual" | null {
  const role = change.role ?? "";
  if (role.startsWith("collision") || change.affects.includes("collision")) return "collision";
  if (role.startsWith("visual") || (change.category === "visual" && change.kind === "geometry")) return "visual";
  return null;
}

/** Only the text changed: no 3D difference to show. */
export function textOnly(diff: ModelDiff): boolean {
  return diff.status === "equivalent" && diff.changes.every((c) => c.category === "formatting" || c.category === "representation" || c.category === "provenance");
}

export type LengthUnit = "m" | "mm";
export type AngleUnit = "rad" | "deg";

const isVector = (v: unknown): v is number[] => Array.isArray(v) && v.every((x) => typeof x === "number");

/** Rounds away float noise such as 0.015000000000000003, and -0. */
export function clean(v: number, digits = 9): number {
  // Below a nanometre or a nanoradian is float noise, such as 1.249e-16, never a change.
  if (Math.abs(v) < 1e-9) return 0;
  return Number(v.toPrecision(digits)) + 0;
}

/** A value of a change in the units chosen: lengths in m or mm, angles in rad or deg. */
export function showValue(v: unknown, unit: string | null | undefined, units: { length: LengthUnit; angle: AngleUnit }): string {
  if (v === null || v === undefined) return "none";
  const scale = unit === "m" && units.length === "mm" ? 1000 : unit === "rad" && units.angle === "deg" ? 180 / Math.PI : 1;
  const shownUnit = unit === "m" ? units.length : unit === "rad" ? units.angle : (unit ?? "");
  const one = (x: number) => String(clean(clean(x) * scale, 6));
  if (typeof v === "number") return `${one(v)}${shownUnit ? ` ${shownUnit}` : ""}`;
  if (isVector(v)) return `(${v.map(one).join(", ")})${shownUnit ? ` ${shownUnit}` : ""}`;
  if (typeof v === "string") return v;
  return JSON.stringify(v);
}

/** The tolerance that applies to a change of this unit, in the units chosen. */
export function toleranceOf(diff: ModelDiff, unit: string | null | undefined, units: { length: LengthUnit; angle: AngleUnit }): string | null {
  const t = diff.tolerances;
  if (unit === "m") return showValue(t.position_m, "m", units);
  if (unit === "rad") return showValue(t.angle_rad, "rad", units);
  if (unit === "kg") return `${t.mass_kg} kg`;
  if (unit === "kg m^2" || unit === "kg*m^2") return `${t.inertia_kg_m2} kg m²`;
  return null;
}

/** The configurations the diff compared poses at, each with its joint values. */
export function configurations(diff: ModelDiff): { name: string; joints: Record<string, number> }[] {
  const seen = new Map<string, Record<string, number>>();
  for (const p of diff.poses) if (!seen.has(p.configuration)) seen.set(p.configuration, p.joints);
  if (!seen.size) seen.set("zero", {});
  return [...seen].map(([name, joints]) => ({ name, joints }));
}

/** The pose impacts that a change explains: those attributed to its joint and field. */
export function posesOf(diff: ModelDiff, change: Change, configuration?: string): PoseImpact[] {
  return diff.poses.filter(
    (p) =>
      (!configuration || p.configuration === configuration) &&
      p.attributed_to?.joint === change.entity &&
      (p.attributed_to.field ?? null) === (change.field ?? null),
  );
}

/** One line for a change, for the list and for a screen reader: words, not color. */
export function summary(change: Change): string {
  const sign = change.code.endsWith("_ADDED") ? "Added" : change.code.endsWith("_REMOVED") ? "Removed" : "Changed";
  return `${sign}: ${change.message}`;
}

/** The whole result as text, for a text-only view, a copy or a screen reader. */
export function asText(diff: ModelDiff, units: { length: LengthUnit; angle: AngleUnit }): string {
  const lines = [`Status: ${diff.status}${diff.complete ? "" : " (incomplete)"}`];
  for (const g of groupRows(diff)) {
    lines.push("", `${g.title} (${g.rows.length})`);
    for (const r of g.rows) {
      const c = r.change;
      const values = c.before !== undefined || c.after !== undefined ? ` [${showValue(c.before, c.unit, units)} -> ${showValue(c.after, c.unit, units)}]` : "";
      lines.push(`- ${summary(c)}${values}${r.ambiguous ? " (pairing uncertain, not overlaid)" : ""}`);
    }
  }
  const changed = diff.poses.filter((p) => p.status !== "unchanged");
  if (changed.length) {
    lines.push("", "Poses");
    for (const p of changed) {
      const by = p.attributed_to ? `, from ${p.attributed_to.joint} ${p.attributed_to.field ?? ""}`.trimEnd() : "";
      const moved = p.distance_m != null ? showValue(p.distance_m, "m", units) : "unknown";
      lines.push(`- ${p.frame} at ${p.configuration}: ${p.status}, moved ${moved}${by}`);
    }
  }
  if (diff.diagnostics.length) {
    lines.push("", "Notes");
    for (const d of diff.diagnostics) lines.push(`- ${d.code}: ${d.message}${d.next_action ? ` ${d.next_action}` : ""}`);
  }
  return lines.join("\n");
}
