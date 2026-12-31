/**
 * The meshes of a workcell's own fixtures (#328): kept in this browser (IndexedDB) by sha256,
 * never uploaded. A scene names a mesh by its file name and digest only, so a scene opened on
 * another computer says which file is missing instead of showing something else.
 */
import { sceneMeshKey } from "./cellUrdf";
import { files } from "./meshFiles";
import { sha256 } from "./projectArchive";
import type { Mesh } from "./scene";

const DB = "rdsa-workcell-meshes";
const STORE = "meshes";

interface Kept {
  sha256: string;
  file: string;
  data: Blob;
}

function open(): Promise<IDBDatabase> | null {
  if (typeof indexedDB === "undefined") return null;
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE, { keyPath: "sha256" });
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("the browser storage cannot be opened"));
  });
}

async function run<T>(mode: IDBTransactionMode, work: (s: IDBObjectStore) => IDBRequest<T>) {
  const opening = open();
  if (!opening) return undefined;
  const db = await opening;
  try {
    return await new Promise<T>((resolve, reject) => {
      const transaction = db.transaction(STORE, mode);
      const request = work(transaction.objectStore(STORE));
      transaction.oncomplete = () => resolve(request.result);
      transaction.onerror = () => reject(transaction.error ?? request.error);
    });
  } finally {
    db.close();
  }
}

const register = (kept: Kept) =>
  files.set(sceneMeshKey({ file: kept.file, sha256: kept.sha256, scale_to_m: 1 }), kept.data);

/** The digests of the meshes this browser has, and each registered for the 3D view. */
export async function loadSceneMeshes(): Promise<Set<string>> {
  const kept = ((await run("readonly", (s) => s.getAll())) ?? []) as Kept[];
  kept.forEach(register);
  return new Set([...knownHere, ...kept.map((k) => k.sha256)]);
}

/** Meshes of this page, also where the browser keeps nothing. */
const knownHere = new Set<string>();

/** Keeps a file; its digest names it in the scene. */
export async function keepSceneMesh(file: File, scaleToM: number): Promise<Mesh> {
  const data = new Uint8Array(await file.arrayBuffer());
  const digest = await sha256(data);
  const kept: Kept = { sha256: digest, file: file.name, data: new Blob([data]) };
  register(kept);
  knownHere.add(digest);
  try {
    await run("readwrite", (s) => s.put(kept));
  } catch {
    // Not kept for the next visit, but shown now; the scene says it is missing next time.
  }
  return { file: file.name, sha256: digest, scale_to_m: scaleToM };
}

/** Mesh addresses of a cell URDF in this browser: a custom-part package that the 3D view reads
 * from the files above. */
export const browserMeshUri = (mesh: Mesh) => `package://rdsa_custom/${sceneMeshKey(mesh)}`;
