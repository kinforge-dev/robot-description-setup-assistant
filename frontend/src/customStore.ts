/** Keeps custom parts in this browser (IndexedDB) until the user removes them. */
import type { CustomPart } from "./custom";
import { forgetMeshes, registerMeshes } from "./customMesh";

const DB = "rdsa-custom-parts";
const STORE = "parts";

function open(): Promise<IDBDatabase> | null {
  if (typeof indexedDB === "undefined") return null; // tests, or a browser that forbids it
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE, { keyPath: "id" });
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("the browser storage cannot be opened"));
    request.onblocked = () => reject(new Error("another tab holds the browser storage"));
  });
}

/**
 * The answer of one request, once its transaction is done: a write counts only when the
 * browser has kept it. Undefined where the browser keeps nothing at all, which is no error.
 */
async function run<T>(
  mode: IDBTransactionMode,
  work: (store: IDBObjectStore) => IDBRequest<T>,
): Promise<T | undefined> {
  const opening = open();
  if (!opening) return undefined;
  const db = await opening;
  try {
    return await new Promise<T>((resolve, reject) => {
      const transaction = db.transaction(STORE, mode);
      const request = work(transaction.objectStore(STORE));
      const failed = () =>
        reject(transaction.error ?? request.error ?? new Error("the browser storage refused it"));
      transaction.oncomplete = () => resolve(request.result);
      transaction.onerror = failed;
      transaction.onabort = failed;
    });
  } finally {
    db.close();
  }
}

/** Throws when the browser has a storage but cannot read it. */
export async function loadParts(): Promise<CustomPart[]> {
  return ((await run("readonly", (s) => s.getAll())) ?? []) as CustomPart[];
}

/** False where the browser keeps nothing: the part is there until the page closes. */
export async function saveCustomPart(part: CustomPart): Promise<boolean> {
  const opening = typeof indexedDB !== "undefined";
  await run("readwrite", (s) => s.put(part));
  return opening;
}

export async function removeCustomPart(id: string): Promise<void> {
  await run("readwrite", (s) => s.delete(id));
}

// ---------------------------------------------------------------- the parts of this page

let known: Promise<Map<string, CustomPart>> | null = null;
let problem: string | null = null;

const reason = (error: unknown) => (error instanceof Error ? error.message : String(error));

/**
 * The parts of the user, read from the browser once. Their meshes are ready to show. When the
 * storage cannot be read, there are none, and storageProblem() says why.
 */
export function customParts(): Promise<Map<string, CustomPart>> {
  known ??= loadParts().then(
    (parts) => {
      for (const part of parts) registerMeshes(part);
      return new Map(parts.map((part) => [part.id, part]));
    },
    (error) => {
      problem = `Your own parts could not be read from this browser: ${reason(error)}`;
      return new Map<string, CustomPart>();
    },
  );
  return known;
}

/** Why the parts of the user could not be read, if they could not. */
export const storageProblem = () => problem;

/** Kept in the browser, or for this page only, and then why. */
export type Kept = { saved: true } | { saved: false; reason: string };

/** The part is there for this page in any case. */
export async function addPart(part: CustomPart): Promise<Kept> {
  const parts = await customParts();
  registerMeshes(part);
  parts.set(part.id, part);
  try {
    return (await saveCustomPart(part))
      ? { saved: true }
      : { saved: false, reason: "this browser keeps no data for this page" };
  } catch (error) {
    return { saved: false, reason: reason(error) };
  }
}

/** Throws, and keeps the part, if the browser could not remove it: it would come back. */
export async function deletePart(id: string): Promise<void> {
  await removeCustomPart(id);
  const parts = await customParts();
  const part = parts.get(id);
  if (part) forgetMeshes(part);
  parts.delete(id);
}
