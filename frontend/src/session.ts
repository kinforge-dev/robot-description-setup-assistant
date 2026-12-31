/**
 * What the page shows, kept in this tab (sessionStorage) so that a reload comes back to it:
 * the page, the catalog filters and the assembly with its turns and joint pose. A new tab
 * starts at the start screen.
 */
import type { PartType, RobotConfig } from "./api";
import type { SavedPose } from "./pose";
import { ID_ORDER, isMoved, offsetFits, type Offset, type Offsets } from "./parts";
import { EMPTY_FORM, type FilterForm } from "./robotFilter";

export type View =
  | "start"
  | "catalog"
  | "builder"
  | "designer"
  | "doctor"
  | "track"
  | "workcell";
export type { AssemblyParts } from "./parts";
import type { AssemblyParts } from "./parts";

export interface Session {
  view: View;
  filter: FilterForm;
  typeFilter: PartType | "";
  assembly: AssemblyParts;
  turns: Record<string, number>;
  offsets?: Offsets; // by part id (#218)
  pose: SavedPose | null;
  /** The Designer shows its comparison of two revisions (#313). */
  compare?: boolean;
}

const KEY = "rdsa-session";
const VERSION = 1;
const VIEWS: readonly View[] = [
  "start",
  "catalog",
  "builder",
  "designer",
  "doctor",
  "track",
  "workcell",
];
const TYPES = ID_ORDER;

export const EMPTY_SESSION: Session = {
  view: "start",
  filter: EMPTY_FORM,
  typeFilter: "",
  assembly: {},
  turns: {},
  pose: null,
};

const isObject = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

const isPart = (v: unknown): v is RobotConfig =>
  isObject(v) && typeof v.id === "string" && typeof v.display_name === "string";

/** Five finite numbers: x, y, z in mm, roll and pitch in degrees. */
export const isOffset = offsetFits;

/** Whatever of it is sound. Anything else is as on a first visit. */
export function parseSession(text: string | null): Session {
  let raw: unknown;
  try {
    raw = text ? JSON.parse(text) : null;
  } catch {
    raw = null;
  }
  if (!isObject(raw) || raw.version !== VERSION) return EMPTY_SESSION;

  const view = VIEWS.includes(raw.view as View) ? (raw.view as View) : "start";

  const filter = { ...EMPTY_FORM };
  if (isObject(raw.filter)) {
    for (const key of Object.keys(EMPTY_FORM) as (keyof FilterForm)[]) {
      const value = raw.filter[key];
      if (typeof value === typeof EMPTY_FORM[key]) (filter as Record<string, unknown>)[key] = value;
    }
  }

  const typeFilter = TYPES.includes(raw.typeFilter as PartType) ? (raw.typeFilter as PartType) : "";

  const assembly: AssemblyParts = {};
  if (isObject(raw.assembly)) {
    for (const type of TYPES) {
      const part = raw.assembly[type];
      // A part in the wrong place is no assembly (#190). Its record is read from the catalog
      // again on load: this one only says which it was.
      if (isPart(part) && (part.type === undefined || part.type === type)) assembly[type] = part;
    }
  }

  const turns: Record<string, number> = {};
  if (isObject(raw.turns)) {
    for (const [id, degrees] of Object.entries(raw.turns)) {
      if (typeof degrees === "number" && Number.isFinite(degrees)) turns[id] = degrees;
    }
  }

  const offsets: Record<string, Offset> = {};
  if (isObject(raw.offsets)) {
    for (const [id, offset] of Object.entries(raw.offsets)) {
      if (isOffset(offset) && isMoved(offset)) offsets[id] = offset;
    }
  }

  let pose: SavedPose | null = null;
  if (isObject(raw.pose) && isObject(raw.pose.pose)) {
    const values = Object.entries(raw.pose.pose).filter(
      (entry): entry is [string, number] =>
        typeof entry[1] === "number" && Number.isFinite(entry[1]),
    );
    pose = {
      ...(typeof raw.pose.key === "string" && { key: raw.pose.key }),
      pose: Object.fromEntries(values),
    };
  }

  return {
    view,
    filter,
    typeFilter,
    assembly,
    turns,
    ...(Object.keys(offsets).length && { offsets }),
    pose,
    ...(raw.compare === true && { compare: true }),
  };
}

export function loadSession(storage: Storage | null = tabStorage()): Session {
  try {
    return parseSession(storage?.getItem(KEY) ?? null);
  } catch {
    return EMPTY_SESSION;
  }
}

/** Nothing happens where the browser keeps nothing, or has no room. */
export function saveSession(session: Session, storage: Storage | null = tabStorage()): void {
  try {
    storage?.setItem(KEY, JSON.stringify({ version: VERSION, ...session }));
  } catch {
    /* ignore */
  }
}

function tabStorage(): Storage | null {
  try {
    return typeof sessionStorage === "undefined" ? null : sessionStorage;
  } catch {
    return null; // a browser that forbids it
  }
}
