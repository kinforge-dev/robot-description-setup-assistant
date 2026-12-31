/**
 * The Robot Designer's draft, kept in this tab (sessionStorage) so that a reload keeps unsaved
 * work (#301). It stays in the browser: not in the address, not sent anywhere. Mesh bytes are
 * not kept (they can be large); after a reload the view says which files to open again.
 */
import type { History } from "./designerModel";
import type { ProjectOrigin } from "./draftExchange";
import type { RobotDefinition } from "./robotDefinition";
import { SCHEMA } from "./robotDefinition";

const KEY = "rdsa-designer";
/** Steps of undo kept over a reload; the page itself keeps HISTORY_LIMIT. */
export const KEPT_STEPS = 50;
const VERSION = 1;

export interface DesignerDraft {
  definition: RobotDefinition;
  /** The definition as last opened or saved, as JSON: unsaved when it differs. */
  baseline: string | null;
  /** The project revision it was opened from, if any. */
  revision: number | null;
  selection: string;
  /** Undo and redo steps, so that a reload can still undo. */
  history?: History;
  /** The draft project it came from (#304), so a change file can still be made after a reload. */
  project?: ProjectOrigin | null;
}

const tab = (): Storage | null => {
  try {
    return typeof sessionStorage === "undefined" ? null : sessionStorage;
  } catch {
    return null;
  }
};

const isSnapshot = (s: unknown): boolean =>
  typeof s === "object" && s !== null && typeof (s as Record<string, unknown>).selection === "string" &&
  typeof ((s as Record<string, unknown>).definition as Record<string, unknown> | null)?.id === "string";

/** Steps that fit the draft: its present is the draft itself. */
function isHistory(h: unknown, d: RobotDefinition): h is History {
  if (typeof h !== "object" || h === null) return false;
  const { past, present, future } = h as History;
  return Array.isArray(past) && Array.isArray(future) && isSnapshot(present) &&
    JSON.stringify(present.definition) === JSON.stringify(d) && [...past, ...future].every(isSnapshot);
}

function isOrigin(o: unknown): o is ProjectOrigin {
  const p = o as ProjectOrigin | null;
  return !!p && typeof p.projectId === "string" && Number.isInteger(p.revision) && typeof p.component === "string" &&
    typeof p.base === "string" && Array.isArray(p.questions) && typeof p.assets === "object";
}

export function loadDraft(storage: Storage | null = tab()): DesignerDraft | null {
  try {
    const raw = JSON.parse(storage?.getItem(KEY) ?? "null");
    if (raw?.version !== VERSION) return null;
    const d = raw.definition;
    if (typeof d !== "object" || d === null || (d.schema !== undefined && d.schema !== SCHEMA) || typeof d.id !== "string")
      return null;
    return {
      definition: d,
      baseline: typeof raw.baseline === "string" ? raw.baseline : null,
      revision: Number.isInteger(raw.revision) ? raw.revision : null,
      selection: typeof raw.selection === "string" ? raw.selection : "@component",
      ...(isHistory(raw.history, d) && { history: raw.history }),
      ...(isOrigin(raw.project) && { project: raw.project }),
    };
  } catch {
    return null;
  }
}

export function saveDraft(draft: DesignerDraft | null, storage: Storage | null = tab()): void {
  try {
    if (!draft) storage?.removeItem(KEY);
    else {
      const history = draft.history && {
        ...draft.history,
        past: draft.history.past.slice(-KEPT_STEPS),
        future: draft.history.future.slice(0, KEPT_STEPS),
      };
      storage?.setItem(KEY, JSON.stringify({ version: VERSION, ...draft, history }));
    }
  } catch {
    /* a full or forbidden storage: the draft lives until the tab closes */
  }
}
