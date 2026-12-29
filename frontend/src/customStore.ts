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
    request.onerror = () => reject(request.error);
  });
}

async function run<T>(
  mode: IDBTransactionMode,
  work: (store: IDBObjectStore) => IDBRequest<T>,
): Promise<T | undefined> {
  const db = await open()?.catch(() => null);
  if (!db) return undefined;
  return new Promise((resolve, reject) => {
    const request = work(db.transaction(STORE, mode).objectStore(STORE));
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  }).finally(() => db.close()) as Promise<T>;
}

export async function loadParts(): Promise<CustomPart[]> {
  return ((await run("readonly", (s) => s.getAll()).catch(() => [])) ?? []) as CustomPart[];
}

/** Nothing happens where the browser keeps nothing: the part is there until the page closes. */
export async function saveCustomPart(part: CustomPart): Promise<void> {
  await run("readwrite", (s) => s.put(part)).catch(() => undefined);
}

export async function removeCustomPart(id: string): Promise<void> {
  await run("readwrite", (s) => s.delete(id)).catch(() => undefined);
}

// ---------------------------------------------------------------- the parts of this page

let known: Promise<Map<string, CustomPart>> | null = null;

/** The parts of the user, read from the browser once. Their meshes are ready to show. */
export function customParts(): Promise<Map<string, CustomPart>> {
  known ??= loadParts().then((parts) => {
    for (const part of parts) registerMeshes(part);
    return new Map(parts.map((part) => [part.id, part]));
  });
  return known;
}

export async function addPart(part: CustomPart): Promise<void> {
  const parts = await customParts();
  registerMeshes(part);
  parts.set(part.id, part);
  await saveCustomPart(part);
}

export async function deletePart(id: string): Promise<void> {
  const parts = await customParts();
  const part = parts.get(id);
  if (part) forgetMeshes(part);
  parts.delete(id);
  await removeCustomPart(id);
}
