/**
 * The datasheet review of a project, read in the browser (#420 on #306).
 *
 * A project keeps its review as evidence records of kind `rdsa.datasheet-review`
 * (rdsa/rdsa/datasheet/project.py). This replays them as rdsa/rdsa/datasheet/review.py does:
 * each proposal's status, the live proposals it disagrees with, and the open claims. A person's
 * decisions are written as an `rdsa.datasheet-decision` file for the agent's
 * apply_datasheet_decisions, which checks them again: the page decides nothing by itself.
 * __tests__/datasheetReview.test.ts checks this twin against cases the Python side writes.
 *
 * Pure: no React, no network.
 */

export const REVIEW_KIND = "rdsa.datasheet-review";
export const DECISION_SCHEMA = "rdsa.datasheet-decision";
export const DECISION_VERSION = "1.0";
const RELATIVE_TOLERANCE = 1e-9;
const ABSOLUTE_TOLERANCE = 1e-12;
/** Properties whose approved value goes into the RobotDefinition: one slot whatever the conditions. */
const DEFINITION = /^(joints\.[a-z][a-z0-9_]*\.limit\.(lower|upper|effort|velocity)|links\.[a-z][a-z0-9_]*\.inertial\.mass_kg)$/;
/** Properties that mean little without the conditions they hold under. */
const NEEDS_CONDITIONS = new Set(["specs.payload", "specs.payload_curve", "specs.repeatability"]);

export type Status = "pending" | "approved" | "rejected" | "superseded" | "needs_reconfirmation";
export type Action = "approve" | "reject" | "reconfirm";

export interface Locator {
  document: string;
  sha256: string;
  page?: number;
  sheet?: string;
  cell?: string;
  row?: number;
  column?: string;
  quote?: string;
}

export interface Condition {
  value: number | string;
  unit?: string | null;
  original?: string;
}

export interface Proposal {
  id: string;
  component: string;
  property: string;
  value: number | string | { x: number[]; x_unit: string; y: number[]; y_unit: string };
  unit?: string | null;
  original: { value: unknown; unit?: string | null; text?: string | null };
  qualifier: string;
  conditions: Record<string, Condition>;
  locator: Locator;
  extractor: { kind: string; name: string; version?: string };
  checks?: Record<string, string>;
  note?: string;
}

export interface Document {
  id: string;
  kind: string;
  name: string;
  sha256: string;
  pages?: number;
}

export interface Decision {
  proposal: string;
  action: Action;
  by: string;
  note?: string;
  supersedes?: string[];
  document_sha256: string;
  locator?: Locator;
  at?: string;
}

export interface Event {
  type: "document" | "proposal" | "decision";
  document?: Document;
  proposal?: Proposal;
  decision?: Decision;
}

export interface Entry {
  proposal: Proposal;
  status: Status;
  decision: Decision | null;
  conflicts: string[];
}

export type ClaimReason = "undecided" | "in_conflict" | "locator_failed" | "document_changed" | "conditions_missing" | "not_measured";

export interface Claim {
  proposal: string;
  component: string;
  property: string;
  reason: ClaimReason;
}

export interface Review {
  events: Event[];
  /** How many events: the review_sequence a decision file names. */
  sequence: number;
  documents: Record<string, Document>;
  entries: Entry[];
}

/** The review from a project's evidence records, in their order. Other kinds are skipped. */
export function readReview(evidence: Record<string, unknown>[]): Review {
  const events = evidence
    .filter((r) => r.kind === REVIEW_KIND && String(r.version ?? "").split(".")[0] === "1")
    .map((r) => ({ type: r.type, document: r.document, proposal: r.proposal, decision: r.decision }) as Event);
  return replay(events);
}

export function replay(events: Event[]): Review {
  const documents: Record<string, Document> = {};
  const proposals = new Map<string, Proposal>();
  for (const e of events) {
    if (e.document) documents[e.document.id] = e.document;
    if (e.proposal && !proposals.has(e.proposal.id)) proposals.set(e.proposal.id, e.proposal);
  }
  const state = new Map<string, [Status, Decision | null]>();
  for (const id of proposals.keys()) state.set(id, ["pending", null]);
  for (const e of events) {
    const d = e.decision;
    if (!d) continue;
    if (d.action === "reject") state.set(d.proposal, ["rejected", d]);
    else {
      state.set(d.proposal, ["approved", d]);
      for (const other of d.supersedes ?? []) state.set(other, ["superseded", d]);
    }
  }
  for (const [id, [status, d]] of state) {
    const doc = documents[proposals.get(id)!.locator.document];
    if (status === "approved" && d && (!doc || doc.sha256 !== d.document_sha256)) state.set(id, ["needs_reconfirmation", d]);
  }
  const live = (id: string) => ["pending", "approved", "needs_reconfirmation"].includes(state.get(id)![0]);
  const entries: Entry[] = [...proposals.values()].map((p) => ({
    proposal: p,
    status: state.get(p.id)![0],
    decision: state.get(p.id)![1],
    conflicts: live(p.id) ? [...proposals.values()].filter((o) => live(o.id) && disagreement(p, o)).map((o) => o.id) : [],
  }));
  return { events, sequence: events.length, documents, entries };
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object")
    return `{${Object.keys(value)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonical((value as Record<string, unknown>)[k])}`)
      .join(",")}}`;
  return JSON.stringify(value ?? null);
}

/** Conditions as Python compares them: value, unit and original, whatever the key order. */
function conditionsKey(p: Proposal): string {
  return canonical(Object.fromEntries(Object.entries(p.conditions ?? {}).map(([k, c]) => [k, { value: c.value, unit: c.unit ?? null, original: c.original ?? "" }])));
}

function slot(p: Proposal): string {
  if (DEFINITION.test(p.property)) return `${p.component} ${p.property}`;
  return `${p.component} ${p.property} ${p.qualifier} ${conditionsKey(p)}`;
}

function close(a: number, b: number): boolean {
  return Math.abs(a - b) <= Math.max(RELATIVE_TOLERANCE * Math.max(Math.abs(a), Math.abs(b)), ABSOLUTE_TOLERANCE);
}

function same(a: Proposal["value"], b: Proposal["value"]): boolean {
  if (typeof a === "number" && typeof b === "number") return close(a, b);
  if (typeof a === "object" && typeof b === "object") {
    const xs = [...a.x, ...a.y];
    const ys = [...b.x, ...b.y];
    return a.x.length === b.x.length && xs.length === ys.length && xs.every((v, i) => close(v, ys[i]));
  }
  return a === b;
}

/** Why a and b cannot both stand, as review.disagreement says, or null. */
export function disagreement(a: Proposal, b: Proposal): "values" | "conditions" | null {
  if (a.id === b.id || a.component !== b.component || a.property !== b.property) return null;
  const differ = conditionsKey(a) !== conditionsKey(b);
  if (slot(a) === slot(b)) return !same(a.value, b.value) ? "values" : differ ? "conditions" : null;
  return a.qualifier === b.qualifier && same(a.value, b.value) && differ ? "conditions" : null;
}

/** What still needs a person, as the MCP tool datasheet_review lists it. */
export function claims(review: Review, component?: string): Claim[] {
  const out: Claim[] = [];
  for (const e of review.entries) {
    const p = e.proposal;
    if (component !== undefined && p.component !== component) continue;
    let reason: ClaimReason | null = null;
    const readBefore = review.documents[p.locator.document]?.sha256 !== p.locator.sha256;
    if (e.status === "needs_reconfirmation" || (e.status === "pending" && readBefore)) reason = "document_changed";
    else if (e.status === "pending")
      reason =
        p.checks?.locator === "fail"
          ? "locator_failed"
          : e.conflicts.length
            ? "in_conflict"
            : NEEDS_CONDITIONS.has(p.property) && !Object.keys(p.conditions ?? {}).length
              ? "conditions_missing"
              : "undecided";
    else if (e.status === "approved" && p.qualifier !== "measured") reason = "not_measured";
    if (reason) out.push({ proposal: p.id, component: p.component, property: p.property, reason });
  }
  return out;
}

/** Where a value was read, as Locator.text() writes it. */
export function where(l: Locator): string {
  const parts = [l.page ? `page ${l.page}` : null, l.sheet ? `sheet ${l.sheet}` : null, l.cell ? `cell ${l.cell}` : null, l.row && !l.cell ? `row ${l.row}` : null];
  return parts.filter(Boolean).join(", ") || "document";
}

export interface DecisionDraft {
  proposal: string;
  action: Action;
  note?: string;
  supersedes?: string[];
  page?: number;
}

/**
 * The live proposals an approval must name in supersedes: the ones that disagree with it or
 * hold its slot already (approved or stale), as review.decide refuses otherwise.
 */
export function mustSupersede(review: Review, id: string): string[] {
  const entry = review.entries.find((e) => e.proposal.id === id);
  if (!entry) return [];
  return review.entries
    .filter(
      (o) =>
        o.proposal.id !== id &&
        ["pending", "approved", "needs_reconfirmation"].includes(o.status) &&
        (disagreement(entry.proposal, o.proposal) || (slot(o.proposal) === slot(entry.proposal) && o.status !== "pending")),
    )
    .map((o) => o.proposal.id);
}

/** The review as it would be after these decisions, for showing them before they are written. */
export function withDecisions(review: Review, drafts: DecisionDraft[], by: string): Review {
  const events = [...review.events];
  for (const d of drafts) {
    const p = review.entries.find((e) => e.proposal.id === d.proposal)?.proposal;
    if (!p) continue;
    const doc = review.documents[p.locator.document];
    events.push({ type: "decision", decision: { proposal: d.proposal, action: d.action, by, note: d.note ?? "", supersedes: d.supersedes ?? [], document_sha256: doc?.sha256 ?? "" } });
  }
  return replay(events);
}

export interface DecisionFile {
  schema: typeof DECISION_SCHEMA;
  version: string;
  project_id: string;
  component: string;
  expected_revision: number;
  review_sequence: number;
  by: string;
  created_by: string;
  decisions: DecisionDraft[];
}

export function decisionFile(projectId: string, component: string, revision: number, review: Review, by: string, decisions: DecisionDraft[]): DecisionFile {
  return {
    schema: DECISION_SCHEMA,
    version: DECISION_VERSION,
    project_id: projectId,
    component,
    expected_revision: revision,
    review_sequence: review.sequence,
    by,
    created_by: "RDSA Robot Designer",
    decisions: decisions.map((d) => ({ proposal: d.proposal, action: d.action, note: d.note ?? "", supersedes: d.supersedes ?? [], ...(d.page ? { page: d.page } : {}) })),
  };
}
