/**
 * The Robot Designer's document model (#301): one RobotDefinition draft, edited by commands that
 * each give a new definition and a selection, so that undo restores both. Everything is pure and
 * runs in the browser; the checks are those of robotDefinition.ts, the twin of the server's.
 *
 * Entities are links, joints and frames. They share one id namespace (decision D3 of #292), so
 * one id names the same entity in the tree, the viewport, the inspector and a diagnostic. Names
 * are labels: renaming never changes an id, so references and the selection stay.
 */
import type { Diagnostic } from "./assemblySpec";
import {
  checkDefinition,
  readiness,
  type Frame,
  type Joint,
  type Link,
  type RobotDefinition,
} from "./robotDefinition";

export type EntityKind = "link" | "joint" | "frame";
/** The selection id of the component itself (its name, kind and root): not an entity id. */
export const COMPONENT = "@component";
export const ID = /^[a-z][a-z0-9_]*$/;
export const HISTORY_LIMIT = 200;
export const JOINT_TYPES = ["revolute", "continuous", "prismatic", "fixed"] as const;
export const FRAME_ROLES = ["mount", "flange", "tcp", "contact", "reference"] as const;

const COLLECTION: Record<EntityKind, "links" | "joints" | "frames"> = {
  link: "links",
  joint: "joints",
  frame: "frames",
};
const KIND: Record<string, EntityKind> = { links: "link", joints: "joint", frames: "frame" };

export type Entity =
  | { kind: "link"; index: number; item: Link }
  | { kind: "joint"; index: number; item: Joint }
  | { kind: "frame"; index: number; item: Frame };

export function findEntity(d: RobotDefinition, id: string): Entity | null {
  const link = (d.links ?? []).findIndex((l) => l.id === id);
  if (link >= 0) return { kind: "link", index: link, item: d.links![link] };
  const joint = (d.joints ?? []).findIndex((j) => j.id === id);
  if (joint >= 0) return { kind: "joint", index: joint, item: d.joints![joint] };
  const frame = (d.frames ?? []).findIndex((f) => f.id === id);
  if (frame >= 0) return { kind: "frame", index: frame, item: d.frames![frame] };
  return null;
}

export const labelOf = (d: RobotDefinition, id: string): string => {
  if (id === COMPONENT) return d.name || d.id;
  const found = findEntity(d, id);
  return found?.item.name || id;
};

/** A field inside an entity as a dot path, array items by number: "origin.translation_m.0". */
export interface Target {
  id: string;
  field: string;
}

/** The entity and field a diagnostic path points at: "joints[0].limit.lower" -> j1, limit.lower. */
export function targetOf(d: RobotDefinition, path: string | null | undefined): Target | null {
  if (path == null) return null;
  const at = /^(links|joints|frames)\[(\d+)\](?:\.(.*))?$/.exec(path);
  if (at) {
    const item = (d[at[1] as "links" | "joints" | "frames"] ?? [])[Number(at[2])];
    if (!item) return null;
    return { id: item.id, field: (at[3] ?? "").replace(/\[(\d+)\]/g, ".$1") };
  }
  const trace = /^provenance\.(links|joints|frames)\.([a-z][a-z0-9_]*)(?:\.(.*))?$/.exec(path);
  if (trace && findEntity(d, trace[2])) return { id: trace[2], field: trace[3] ?? "" };
  if (/^(id|name|kind|root|links|joints|frames|version)\b/.test(path))
    return { id: COMPONENT, field: path.split(/[.[]/)[0] };
  return null;
}

// Tree --------------------------------------------------------------------------------------

export interface Row {
  id: string;
  kind: EntityKind | "component";
  depth: number;
  /** Not reached from the root: the definition can be saved, but not exported. */
  detached: boolean;
}

/** The hierarchy: each link, then its frames, then the joints to its children and their links. */
export function rows(d: RobotDefinition): Row[] {
  const out: Row[] = [{ id: COMPONENT, kind: "component", depth: 0, detached: false }];
  const joints = d.joints ?? [];
  const frames = d.frames ?? [];
  const seen = new Set<string>();
  const visit = (link: Link, depth: number, detached: boolean) => {
    if (seen.has(link.id)) return;
    seen.add(link.id);
    out.push({ id: link.id, kind: "link", depth, detached });
    for (const f of frames) {
      if (f.link !== link.id || seen.has(f.id)) continue;
      seen.add(f.id);
      out.push({ id: f.id, kind: "frame", depth: depth + 1, detached });
    }
    for (const j of joints) {
      if (j.parent !== link.id || seen.has(j.id)) continue;
      seen.add(j.id);
      out.push({ id: j.id, kind: "joint", depth: depth + 1, detached });
      const child = (d.links ?? []).find((l) => l.id === j.child);
      if (child) visit(child, depth + 2, detached);
    }
  };
  const root = (d.links ?? []).find((l) => l.id === d.root);
  if (root) visit(root, 1, false);
  for (const link of d.links ?? []) visit(link, 1, true);
  for (const j of joints) if (!seen.has(j.id)) out.push({ id: j.id, kind: "joint", depth: 1, detached: true });
  for (const f of frames) if (!seen.has(f.id)) out.push({ id: f.id, kind: "frame", depth: 1, detached: true });
  return out;
}

// References and deleting -------------------------------------------------------------------

export interface Reference {
  id: string; // the entity that refers
  field: string; // its field that holds the id
}

/** Who names this id: joints by parent, child or coupling, frames by link, the component by root. */
export function references(d: RobotDefinition, id: string): Reference[] {
  const out: Reference[] = [];
  if (d.root === id) out.push({ id: COMPONENT, field: "root" });
  for (const j of d.joints ?? []) {
    if (j.parent === id) out.push({ id: j.id, field: "parent" });
    if (j.child === id) out.push({ id: j.id, field: "child" });
    if (j.coupling?.joint === id) out.push({ id: j.id, field: "coupling.joint" });
  }
  for (const f of d.frames ?? []) if (f.link === id) out.push({ id: f.id, field: "link" });
  return out;
}

export interface DeletePlan {
  id: string;
  /** Every entity that goes, the asked one first. */
  remove: string[];
  /** What stays but changes: a coupling that named a removed joint, a link left without joint. */
  change: { id: string; what: string }[];
  /** Why it cannot be deleted at all, with what to do instead. */
  blocked: string | null;
}

/**
 * What deleting this entity takes with it. A link takes the joint that holds it, its frames
 * and everything below it; a joint leaves its child link detached. Nothing goes unlisted.
 */
export function planDelete(d: RobotDefinition, id: string): DeletePlan {
  const plan: DeletePlan = { id, remove: [], change: [], blocked: null };
  const found = findEntity(d, id);
  if (!found) return { ...plan, blocked: "It is not in this definition." };
  if (found.kind === "link" && d.root === id)
    return {
      ...plan,
      blocked: "It is the root link. Make another link the root first, in the component's properties.",
    };
  const remove = new Set<string>();
  const joints = d.joints ?? [];
  const dropLink = (link: string) => {
    if (remove.has(link)) return;
    remove.add(link);
    for (const f of d.frames ?? []) if (f.link === link) remove.add(f.id);
    for (const j of joints) {
      if (j.child === link) remove.add(j.id);
      if (j.parent === link) {
        remove.add(j.id);
        dropLink(j.child);
      }
    }
  };
  if (found.kind === "link") dropLink(id);
  else {
    remove.add(id);
    if (found.kind === "joint" && found.item.child && findEntity(d, found.item.child)?.kind === "link")
      plan.change.push({ id: found.item.child, what: "is left without a joint to the root" });
  }
  for (const j of joints) {
    if (!remove.has(j.id) && j.coupling && remove.has(j.coupling.joint))
      plan.change.push({ id: j.id, what: `loses its coupling to ${j.coupling.joint}` });
  }
  plan.remove = [id, ...[...remove].filter((other) => other !== id)];
  return plan;
}

const clone = <T>(value: T): T => structuredClone(value);

function dropProvenance(d: RobotDefinition, ids: Set<string>) {
  if (!d.provenance) return;
  for (const key of Object.keys(d.provenance)) {
    const [top, owner] = key.split(".");
    if (KIND[top] && ids.has(owner)) delete d.provenance[key];
  }
}

export function applyDelete(d: RobotDefinition, plan: DeletePlan): RobotDefinition {
  if (plan.blocked) throw new Error(plan.blocked);
  const gone = new Set(plan.remove);
  const next = clone(d);
  next.links = (next.links ?? []).filter((l) => !gone.has(l.id));
  next.joints = (next.joints ?? []).filter((j) => !gone.has(j.id));
  next.frames = (next.frames ?? []).filter((f) => !gone.has(f.id));
  for (const j of next.joints) {
    if (j.coupling && gone.has(j.coupling.joint)) {
      delete j.coupling;
      if (next.provenance) delete next.provenance[`joints.${j.id}.coupling`];
    }
  }
  dropProvenance(next, gone);
  return next;
}

// Editing -----------------------------------------------------------------------------------

/** An id that is not taken, from a wanted one: base, base_2, base_3... */
export function freeId(d: RobotDefinition, wanted: string): string {
  const base = wanted.toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^[^a-z]+/, "").replace(/_+$/, "") || "part";
  const taken = (id: string) => !!findEntity(d, id);
  if (!taken(base)) return base;
  for (let n = 2; ; n++) if (!taken(`${base}_${n}`)) return `${base}_${n}`;
}

export function getField(item: unknown, field: string): unknown {
  if (!field) return item;
  return field.split(".").reduce<unknown>((at, key) => (at == null ? undefined : (at as Record<string, unknown>)[key]), item);
}

function setPath(item: Record<string, unknown>, field: string, value: unknown) {
  const keys = field.split(".");
  let at: Record<string, unknown> = item;
  keys.slice(0, -1).forEach((key, i) => {
    if (at[key] == null) at[key] = /^\d+$/.test(keys[i + 1]) ? [] : {};
    at = at[key] as Record<string, unknown>;
  });
  const last = keys[keys.length - 1];
  if (value === undefined) {
    if (Array.isArray(at)) at[Number(last)] = undefined as never;
    else delete at[last];
  } else at[last] = value;
}

/** An empty object or an array with holes left by clearing a field: gone, so the value is unknown. */
function prune(item: Record<string, unknown>, field: string) {
  const keys = field.split(".");
  for (let n = keys.length - 1; n > 0; n--) {
    const parent = getField(item, keys.slice(0, n - 1).join(".")) as Record<string, unknown>;
    const here = parent?.[keys[n - 1]];
    const empty = Array.isArray(here)
      ? here.some((v) => v == null)
      : here != null && typeof here === "object" && !Object.keys(here).length;
    if (!empty) return;
    delete parent[keys[n - 1]];
  }
}

/** The provenance key of a field: "joints.j1.limit.upper"; vectors are one value. */
export function provenanceKey(kind: EntityKind, id: string, field: string): string {
  const parts = field.split(".").filter((p) => !/^\d+$/.test(p));
  if (parts[0] === "geometry") parts.splice(1); // a geometry item is traced as a whole
  return [COLLECTION[kind], id, ...parts].join(".");
}

/**
 * Set one field of an entity, or of the component (COMPONENT), and trace it to the user.
 * undefined clears it: the value becomes unknown, which a draft may be.
 */
export function setField(d: RobotDefinition, id: string, field: string, value: unknown): RobotDefinition {
  const next = clone(d);
  if (id === COMPONENT) {
    setPath(next as unknown as Record<string, unknown>, field, value);
    return next;
  }
  const found = findEntity(next, id);
  if (!found) throw new Error(`no entity ${id}`);
  if (field === "id") throw new Error("ids do not change: rename the label instead");
  const item = found.item as unknown as Record<string, unknown>;
  setPath(item, field, value);
  if (value === undefined) prune(item, field);
  if (field !== "name") {
    const key = provenanceKey(found.kind, id, field);
    next.provenance = { ...(next.provenance ?? {}) };
    // A trace of a part of the field no longer says where the new value came from.
    for (const old of Object.keys(next.provenance)) if (old.startsWith(`${key}.`)) delete next.provenance[old];
    if (getField(item, key.split(".").slice(2).join(".")) === undefined) delete next.provenance[key];
    else next.provenance[key] = { provenance: "user" };
  }
  return next;
}

/** A new label. The id, and so every reference and the selection, stays. */
export function rename(d: RobotDefinition, id: string, name: string): RobotDefinition {
  const label = name.trim();
  return setField(d, id, "name", label ? label : undefined);
}

/**
 * A new link below a parent link, with the joint that holds it. Only the type of that joint is
 * given; its origin, axis and limits are unknown until someone says them (never invented).
 */
export function addLink(
  d: RobotDefinition,
  parent: string,
  options: { id?: string; type: Joint["type"] },
): { definition: RobotDefinition; selected: string } {
  if (findEntity(d, parent)?.kind !== "link") throw new Error(`${parent} is not a link`);
  const next = clone(d);
  const id = freeId(next, options.id ?? "link");
  next.links = [...(next.links ?? []), { id }];
  const joint = freeId(next, `${id}_joint`);
  next.joints = [...(next.joints ?? []), { id: joint, type: options.type, parent, child: id }];
  return { definition: next, selected: id };
}

/** A new frame on a link. Its transform is unknown until given. */
export function addFrame(
  d: RobotDefinition,
  link: string,
  role: string,
  wanted?: string,
): { definition: RobotDefinition; selected: string } {
  if (findEntity(d, link)?.kind !== "link") throw new Error(`${link} is not a link`);
  const next = clone(d);
  const id = freeId(next, wanted ?? role);
  next.frames = [...(next.frames ?? []), { id, role, link }];
  return { definition: next, selected: id };
}

/** A copy beside the original: a link with its joint (and the geometry of the link), or a frame. */
export function duplicate(d: RobotDefinition, id: string): { definition: RobotDefinition; selected: string } {
  const found = findEntity(d, id);
  if (!found) throw new Error(`no entity ${id}`);
  const next = clone(d);
  const traced = (from: EntityKind, old: string, now: string) => {
    for (const [key, trace] of Object.entries(d.provenance ?? {})) {
      const [top, owner, ...rest] = key.split(".");
      if (top === COLLECTION[from] && owner === old) next.provenance![[top, now, ...rest].join(".")] = clone(trace);
    }
  };
  if (found.kind === "frame") {
    const copy = { ...clone(found.item), id: freeId(next, `${id}_copy`) };
    next.frames = [...(next.frames ?? []), copy];
    traced("frame", id, copy.id);
    return { definition: next, selected: copy.id };
  }
  const linkId = found.kind === "link" ? id : found.item.child;
  const link = (d.links ?? []).find((l) => l.id === linkId);
  if (!link) throw new Error(`${id} holds no link`);
  if (d.root === linkId) throw new Error("the root link cannot be copied: it would be a second root");
  const copy = { ...clone(link), id: freeId(next, `${linkId}_copy`) };
  next.links = [...(next.links ?? []), copy];
  traced("link", linkId, copy.id);
  const holder = (d.joints ?? []).find((j) => j.child === linkId);
  if (holder) {
    const joint = { ...clone(holder), id: freeId(next, `${holder.id}_copy`), child: copy.id };
    delete joint.coupling;
    next.joints = [...(next.joints ?? []), joint];
    traced("joint", holder.id, joint.id);
  }
  return { definition: next, selected: copy.id };
}

// Diagnostics -------------------------------------------------------------------------------

export type Severity = "blocker" | "question" | "advisory";
export interface Finding extends Diagnostic {
  /** blocker: the draft cannot be saved; question: the profile needs it; advisory: a warning. */
  level: Severity;
  target: Target | null;
}

/** What stops saving, what the chosen profile still needs, and warnings: each with its entity. */
export function diagnose(d: RobotDefinition, profile: string): Finding[] {
  const out: Finding[] = [];
  const saved = checkDefinition(d);
  for (const diag of saved)
    out.push({ ...diag, level: diag.severity === "error" ? "blocker" : "advisory", target: targetOf(d, diag.path) });
  // Readiness needs a saveable draft: it walks references that the check proved.
  if (!saved.some((diag) => diag.severity === "error"))
    for (const diag of readiness(d, profile)) out.push({ ...diag, level: "question", target: targetOf(d, diag.path) });
  return out;
}

export const canSave = (findings: Finding[]) => !findings.some((f) => f.level === "blocker");

// History -----------------------------------------------------------------------------------

export interface Snapshot {
  definition: RobotDefinition;
  selection: string;
  label: string; // what made it, for "Undo rename"
}
export interface History {
  past: Snapshot[];
  present: Snapshot;
  future: Snapshot[];
}

export const start = (definition: RobotDefinition, selection = COMPONENT): History => ({
  past: [],
  present: { definition, selection, label: "open" },
  future: [],
});

export function commit(h: History, definition: RobotDefinition, selection: string, label: string): History {
  return {
    past: [...h.past, h.present].slice(-HISTORY_LIMIT),
    present: { definition, selection, label },
    future: [],
  };
}

/** Undo restores the graph and the selection that the edit was made with. */
export function undo(h: History): History {
  const last = h.past[h.past.length - 1];
  if (!last) return h;
  return {
    past: h.past.slice(0, -1),
    present: last,
    future: [h.present, ...h.future],
  };
}

export function redo(h: History): History {
  const [next, ...rest] = h.future;
  if (!next) return h;
  return { past: [...h.past, h.present], present: next, future: rest };
}

/** The selection is not an edit: it moves without a step of undo. */
export const select = (h: History, selection: string): History => ({
  ...h,
  present: { ...h.present, selection },
});
