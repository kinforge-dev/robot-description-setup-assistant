/**
 * Handing a draft between the Robot Designer and an agent (#304), with no connection between
 * them: files only.
 *
 * An agent's draft is a project (#294). The page opens it as a ZIP, the engineer edits it, and the
 * page writes a change file (`rdsa.draft-change` 1.0). That file is an `edit_draft` request of
 * #298: the revision it was made on, edits by entity path (ids, not list positions) and the
 * questions it answers. `apply_draft_change` (rdsa/rdsa/authoring/exchange.py) applies it, and a
 * draft that moved on since that revision refuses it with PROJECT_REVISION_CONFLICT.
 *
 * Pure: no React, no network. Nothing here sends anything anywhere.
 */
import type { Diagnostic } from "./assemblySpec";
import type { AssetRecord } from "./projectArchive";
import { sha256 } from "./projectArchive";
import type { RobotDefinition } from "./robotDefinition";
import { checkDefinition, readiness } from "./robotDefinition";

export const CHANGE_SCHEMA = "rdsa.draft-change";
export const CHANGE_VERSION = "1.0";
/** The collections whose items are named by id in an entity path. */
const ITEMS = ["links", "joints", "frames"] as const;
/** Fields of a component that no edit may change (as in drafts.apply). */
const FIXED = new Set(["id", "schema", "version"]);

export interface DraftEdit {
  op: "set" | "add" | "remove";
  path: string;
  value?: unknown;
}

/** Where a draft came from: enough to send changes back, and nothing of this computer. */
export interface ProjectOrigin {
  projectId: string;
  title: string;
  /** The revision the ZIP was exported at: the change file's expected_revision. */
  revision: number;
  component: string;
  /** The component as that revision has it, as JSON: what the edits are made against. */
  base: string;
  /** The revision's assets by logical path (from the archive). */
  assets: Record<string, AssetRecord>;
  /** The questions the draft had at that revision. */
  questions: Question[];
}

export interface Question {
  code: string;
  message: string;
  /** The entity path an answer sets, as draft_questions gives it. */
  path: string;
  /** The definition path, for focusing the field. */
  at: string | null;
}

export interface Answer {
  code: string;
  path: string;
  asked_at_revision: number;
  source?: string;
}

export interface ChangeFile {
  schema: typeof CHANGE_SCHEMA;
  version: typeof CHANGE_VERSION;
  project_id: string;
  component: string;
  expected_revision: number;
  edits: DraftEdit[];
  idempotency_key: string;
  answers: Answer[];
  created_by: string;
  message: string;
}

export class ExchangeError extends Error {
  constructor(readonly diagnostic: Diagnostic) {
    super(`${diagnostic.code}: ${diagnostic.message}`);
  }
}

const refuse = (code: string, message: string, next_action: string, path?: string): never => {
  throw new ExchangeError({ code, severity: "error", message, next_action, path: path ?? null });
};

const same = (a: unknown, b: unknown) => canonical(a) === canonical(b);

/** JSON with sorted keys, so equal values give equal text. */
export function canonical(value: unknown): string {
  return JSON.stringify(value, (_key, v) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, (v as Record<string, unknown>)[k]]))
      : v,
  );
}

// Entity paths --------------------------------------------------------------------------------

/** links[1].geometry[0].mesh.unit -> <component>/links/link1/geometry/body/mesh/unit (drafts.entity_path) */
export function entityPath(component: string, d: RobotDefinition, path: string | null | undefined): string | null {
  if (path == null) return null;
  let node: unknown = d;
  const out = [component];
  for (const piece of path.split(".")) {
    const at = /^([a-z_]+)\[(\d+)\]$/.exec(piece);
    if (at && node && typeof node === "object") {
      const items = ((node as Record<string, unknown>)[at[1]] as Record<string, unknown>[] | undefined) ?? [];
      const item = items[Number(at[2])] ?? {};
      out.push(at[1], String(item.id ?? at[2]));
      node = item;
    } else {
      out.push(piece);
      node = node && typeof node === "object" ? (node as Record<string, unknown>)[piece] : undefined;
    }
  }
  return out.join("/");
}

/** The questions a profile still asks of a definition, with the entity path an answer sets. */
export function questionsOf(component: string, d: RobotDefinition, profile: string): Question[] {
  let found: Diagnostic[];
  try {
    found = readiness(d, profile);
  } catch {
    return [];
  }
  return found.map((q) => ({
    code: q.code,
    message: q.message,
    path: entityPath(component, d, q.path) ?? component,
    at: q.path ?? null,
  }));
}

// Edits ---------------------------------------------------------------------------------------

/** What makes ``current`` out of ``base``, as edits by entity path. */
export function diffEdits(component: string, base: RobotDefinition, current: RobotDefinition): DraftEdit[] {
  const edits: DraftEdit[] = [];
  const b = base as unknown as Record<string, unknown>;
  const c = current as unknown as Record<string, unknown>;
  for (const key of FIXED)
    if (!same(b[key], c[key]))
      refuse("DESIGNER_CHANGE_FIXED_FIELD", `the ${key} of a component is not changed by an edit`, "Save it as a new definition instead.", key);
  for (const collection of ITEMS) {
    const before = (b[collection] as Record<string, unknown>[] | undefined) ?? [];
    const after = (c[collection] as Record<string, unknown>[] | undefined) ?? [];
    const now = new Map(after.map((item) => [String(item.id), item]));
    const was = new Map(before.map((item) => [String(item.id), item]));
    for (const [id, item] of was) {
      const next = now.get(id);
      if (!next) {
        edits.push({ op: "remove", path: `${component}/${collection}/${id}` });
        continue;
      }
      // A field taken away cannot be set to nothing, so the whole item is written again.
      if (Object.keys(item).some((field) => !(field in next))) {
        edits.push({ op: "remove", path: `${component}/${collection}/${id}` });
        edits.push({ op: "add", path: `${component}/${collection}`, value: next });
        continue;
      }
      for (const field of Object.keys(next).sort())
        if (field !== "id" && !same(item[field], next[field]))
          edits.push({ op: "set", path: `${component}/${collection}/${id}/${field}`, value: next[field] });
    }
    for (const [id, item] of now) if (!was.has(id)) edits.push({ op: "add", path: `${component}/${collection}`, value: item });
  }
  for (const key of Object.keys(b))
    if (!FIXED.has(key) && !(ITEMS as readonly string[]).includes(key) && !(key in c))
      refuse(
        "DESIGNER_CHANGE_LOSSY",
        `the change takes away ${key}, which an edit cannot do without losing it`,
        "Put a value back, or save a new definition instead.",
        key,
      );
  for (const key of Object.keys(c).sort())
    if (!FIXED.has(key) && !(ITEMS as readonly string[]).includes(key) && !same(b[key], c[key]))
      edits.push({ op: "set", path: `${component}/${key}`, value: c[key] });
  return edits;
}

/** The definition with the edits made, as drafts.apply makes it. */
export function applyEdits(component: string, d: RobotDefinition, edits: DraftEdit[]): RobotDefinition {
  const out = JSON.parse(JSON.stringify(d)) as Record<string, unknown>;
  for (const edit of edits) {
    const parts = edit.path.split("/");
    if (parts[0] !== component || parts.length < 2) refuse("DRAFT_INVALID_PATH", `${edit.path} is not on ${component}`, "Check the path.", edit.path);
    let node: unknown = out;
    for (const name of parts.slice(1, -1)) {
      if (Array.isArray(node)) {
        node = node.find((item) => (item as Record<string, unknown>)?.id === name);
        if (!node) refuse("DRAFT_UNKNOWN_ENTITY", `nothing has the id ${name}`, "Add the item first.", edit.path);
      } else {
        const obj = node as Record<string, unknown>;
        if (obj[name] == null) obj[name] = (ITEMS as readonly string[]).includes(name) ? [] : {};
        node = obj[name];
      }
    }
    const last = parts[parts.length - 1];
    if (edit.op === "set") {
      if (Array.isArray(node)) {
        const index = node.findIndex((item) => (item as Record<string, unknown>)?.id === last);
        if (index < 0) refuse("DRAFT_UNKNOWN_ENTITY", `nothing has the id ${last}`, "Add the item first.", edit.path);
        node[index] = clone(edit.value);
      } else (node as Record<string, unknown>)[last] = clone(edit.value);
    } else if (edit.op === "add") {
      const obj = node as Record<string, unknown>;
      const items = (obj[last] ??= []) as Record<string, unknown>[];
      const id = (edit.value as Record<string, unknown>)?.id;
      if (items.some((item) => item.id === id)) refuse("DRAFT_EXISTS", `${String(id)} is there already`, "Set its fields instead.", edit.path);
      items.push(clone(edit.value) as Record<string, unknown>);
    } else {
      if (!Array.isArray(node)) refuse("DRAFT_INVALID_EDIT", "remove takes an item of a list by its id", "Give a path such as arm/joints/j2.", edit.path);
      const index = (node as Record<string, unknown>[]).findIndex((item) => item?.id === last);
      if (index < 0) refuse("DRAFT_UNKNOWN_ENTITY", `nothing has the id ${last}`, "Check the path.", edit.path);
      (node as unknown[]).splice(index, 1);
    }
  }
  return out as unknown as RobotDefinition;
}

const clone = <T>(value: T): T => (value === undefined ? value : (JSON.parse(JSON.stringify(value)) as T));

/** The entity an edit is about: an added item is named by its id, like a set or a remove. */
export function editKey(edit: DraftEdit): string {
  return edit.op === "add" ? `${edit.path}/${String((edit.value as Record<string, unknown>)?.id)}` : edit.path;
}

const overlaps = (a: string, b: string) => a === b || a.startsWith(`${b}/`) || b.startsWith(`${a}/`);

// Answers and the change file -----------------------------------------------------------------

/** The questions of the base revision that the current definition no longer asks. */
export function answered(origin: ProjectOrigin, current: RobotDefinition, profile: string): Question[] {
  const open = new Set(questionsOf(origin.component, current, profile).map((q) => `${q.code} ${q.path}`));
  return origin.questions.filter((q) => !open.has(`${q.code} ${q.path}`));
}

/** The provenance key of a question's field (`frames.tool.transform`), for its source. */
export function traceKey(question: Question): string | null {
  const [collection, id, ...field] = question.path.split("/").slice(1);
  if (!(ITEMS as readonly string[]).includes(collection) || !id || !field.length) return null;
  // As designerModel.provenanceKey: a geometry item is traced as a whole, vectors are one value.
  const rest = field[0] === "geometry" ? ["geometry"] : field.filter((p) => !/^\d+$/.test(p));
  return [collection, id, ...rest].join(".");
}

export async function makeChange(
  origin: ProjectOrigin,
  current: RobotDefinition,
  profile: string,
  message = "",
): Promise<ChangeFile> {
  const base = JSON.parse(origin.base) as RobotDefinition;
  const edits = diffEdits(origin.component, base, current);
  if (!edits.length) refuse("DESIGNER_CHANGE_EMPTY", "nothing changed since the revision you opened", "Edit something first.");
  const answers = answered(origin, current, profile).map((q) => {
    const key = traceKey(q);
    const source = key ? current.provenance?.[key]?.source : undefined;
    return { code: q.code, path: q.path, asked_at_revision: origin.revision, ...(source ? { source } : {}) };
  });
  const digest = await sha256(new TextEncoder().encode(canonical([origin.projectId, origin.revision, edits])));
  return {
    schema: CHANGE_SCHEMA,
    version: CHANGE_VERSION,
    project_id: origin.projectId,
    component: origin.component,
    expected_revision: origin.revision,
    edits,
    idempotency_key: `sha256:${digest}`,
    answers,
    created_by: "rdsa robot designer",
    message: message || `Designer change on revision ${origin.revision}`,
  };
}

// A newer revision ----------------------------------------------------------------------------

export interface Conflict {
  key: string;
  mine: DraftEdit[];
  theirs: DraftEdit[];
  /**
   * Set when the newer revision deleted the item my edits are on (#455): the item as I have it,
   * which "mine" puts back whole. All my edits on that item are one conflict, keyed by the item.
   */
  restore?: { collection: string; item: Record<string, unknown> };
}

export interface Rebase {
  /** The newer revision with every edit of mine that touches nothing it changed. */
  merged: RobotDefinition;
  /** Edits of mine kept as they are. */
  kept: DraftEdit[];
  /** The same entity changed on both sides: someone has to choose. */
  conflicts: Conflict[];
}

/**
 * My edits (``base`` to ``mine``) made again on a newer revision (``base`` to ``theirs``).
 * Where both sides changed the same entity, nothing is chosen here.
 */
export function rebase(component: string, base: RobotDefinition, mine: RobotDefinition, theirs: RobotDefinition): Rebase {
  const my = diffEdits(component, base, mine);
  const their = diffEdits(component, base, theirs);
  // Items the newer revision deleted (a remove with no add of the same id after it).
  const added = new Set(their.filter((t) => t.op === "add").map(editKey));
  const deleted = their.filter((t) => t.op === "remove" && !added.has(t.path)).map((t) => t.path);
  const kept: DraftEdit[] = [];
  const conflicts = new Map<string, Conflict>();
  for (const edit of my) {
    let key = editKey(edit);
    const gone = edit.op === "remove" ? undefined : deleted.find((path) => key === path || key.startsWith(`${path}/`));
    const hit = their.filter((t) => overlaps(editKey(t), gone ?? key));
    // The same value on both sides is no conflict.
    if (!hit.length || (hit.length === 1 && canonical(hit[0]) === canonical(edit))) {
      if (!hit.length) kept.push(edit);
      continue;
    }
    let restore: Conflict["restore"];
    if (gone) {
      // Edit versus delete: "mine" has to bring the whole item back, as I have it.
      key = gone;
      const [, collection, id] = gone.split("/");
      const items = ((mine as unknown as Record<string, unknown>)[collection] as Record<string, unknown>[] | undefined) ?? [];
      const item = items.find((i) => String(i.id) === id);
      if (item) restore = { collection, item: clone(item) };
    }
    const found = conflicts.get(key) ?? { key, mine: [], theirs: hit, ...(restore ? { restore } : {}) };
    found.mine.push(edit);
    conflicts.set(key, found);
  }
  return { merged: applyEdits(component, theirs, kept), kept, conflicts: [...conflicts.values()] };
}

/**
 * The rebase with each conflict decided: "mine" applies my edits for it on top, and puts back an
 * item the newer revision deleted. Throws ExchangeError, and changes nothing, when a choice
 * would leave the definition with a problem the newer revision did not have, such as a frame put
 * back on a link the newer revision deleted (DESIGNER_MERGE_BROKEN).
 */
export function resolve(component: string, result: Rebase, choices: Record<string, "mine" | "theirs">): RobotDefinition {
  const chosen = result.conflicts.filter((c) => choices[c.key] === "mine");
  const mine: DraftEdit[] = chosen.flatMap((c) =>
    c.restore ? [{ op: "add", path: `${component}/${c.restore.collection}`, value: c.restore.item }] : c.mine,
  );
  // Taking mine over theirs: the item is written as mine has it.
  let out = result.merged;
  for (const edit of mine) {
    try {
      out = applyEdits(component, out, [edit]);
    } catch (e) {
      if (!(e instanceof ExchangeError) || edit.op !== "add" || e.diagnostic.code !== "DRAFT_EXISTS") throw e;
      out = applyEdits(component, out, [{ op: "set", path: editKey(edit), value: edit.value }]);
    }
  }
  if (chosen.length) {
    const before = new Set(checkDefinition(result.merged).filter((f) => f.severity === "error").map((f) => `${f.code} ${f.message}`));
    const broken = checkDefinition(out).filter((f) => f.severity === "error" && !before.has(`${f.code} ${f.message}`));
    if (broken.length)
      refuse(
        "DESIGNER_MERGE_BROKEN",
        `keeping your side would leave the definition broken: ${broken[0].message}`,
        "Choose the newer revision for this conflict, or open it without your changes and make them again.",
        broken[0].path ?? undefined,
      );
  }
  return out;
}

// Assets --------------------------------------------------------------------------------------

export interface MissingAsset {
  path: string;
  /** The project's record of the file, if it has one. */
  record: AssetRecord | null;
  /** Links whose geometry uses it. */
  links: string[];
}

/** Mesh files the definition names that this page has no bytes of. */
export function missingAssets(
  d: RobotDefinition,
  bytes: Map<string, Uint8Array>,
  assets: Record<string, AssetRecord> = {},
): MissingAsset[] {
  const found = new Map<string, MissingAsset>();
  for (const link of d.links ?? [])
    for (const g of link.geometry ?? []) {
      const path = g.mesh?.path;
      if (!path || bytes.has(path)) continue;
      const entry = found.get(path) ?? { path, record: assets[path] ?? null, links: [] };
      if (!entry.links.includes(link.id)) entry.links.push(link.id);
      found.set(path, entry);
    }
  return [...found.values()].sort((a, b) => a.path.localeCompare(b.path));
}

export type Relink = { status: "match" } | { status: "differs"; expected: string; observed: string } | { status: "unrecorded"; observed: string };

/** How a file the user picked compares with the project's record of the missing one. */
export async function checkRelink(asset: MissingAsset, data: Uint8Array): Promise<Relink> {
  const observed = await sha256(data);
  if (!asset.record) return { status: "unrecorded", observed };
  if (asset.record.sha256 === observed) return { status: "match" };
  return { status: "differs", expected: asset.record.sha256, observed };
}

// Opening and tracing ---------------------------------------------------------------------------

/** The origin of one component of an opened project ZIP. */
export function originOf(
  archive: { manifest: Record<string, unknown>; head: { number: number; content: { assets: Record<string, AssetRecord> } }; components: Record<string, RobotDefinition> },
  component: string,
  profile: string,
): ProjectOrigin {
  const d = archive.components[component];
  if (!d) refuse("DRAFT_UNKNOWN_ENTITY", `the project has no component ${component}`, "Choose one of its components.");
  return {
    projectId: String(archive.manifest.id ?? ""),
    title: String(archive.manifest.name ?? ""),
    revision: archive.head.number,
    component,
    base: JSON.stringify(d),
    assets: archive.head.content.assets ?? {},
    questions: questionsOf(component, d, profile),
  };
}

/** The definition with the source of a traced value written down (an answer's datasheet, say). */
export function withSource(d: RobotDefinition, key: string, source: string): RobotDefinition {
  const trace = d.provenance?.[key];
  if (!trace) refuse("DESIGNER_NO_TRACE", "this value has no trace to add a source to", "Set the value first.", key);
  const next = JSON.parse(JSON.stringify(d)) as RobotDefinition;
  const text = source.trim();
  next.provenance![key] = { ...trace, ...(text ? { source: text } : {}) };
  if (!text) delete next.provenance![key].source;
  return next;
}
