import * as THREE from "three";

/**
 * Parsed meshes, kept while the page is open (#196). A model that comes again, or the same
 * model with its collision shapes, does not fetch and parse its meshes again.
 *
 * Each model gets a copy that shares the geometry but has materials of its own, as it changes
 * them. Disposing a model frees what the graphics card holds; three.js sends a kept geometry
 * there again when a later model uses it.
 */
export const KEEP_MESHES = 300;

const kept = new Map<string, Promise<THREE.Object3D>>();

export async function keptMesh(
  url: string,
  load: (url: string) => Promise<THREE.Object3D>,
): Promise<THREE.Object3D> {
  let found = kept.get(url);
  if (found) {
    kept.delete(url); // to the end: the most recently used
  } else {
    found = load(url);
    found.catch(() => kept.delete(url));
  }
  kept.set(url, found);
  while (kept.size > KEEP_MESHES) kept.delete(kept.keys().next().value as string);
  return copy(await found);
}

function copy(original: THREE.Object3D): THREE.Object3D {
  const made = original.clone(true);
  made.traverse((object) => {
    const mesh = object as THREE.Mesh;
    if (!mesh.isMesh) return;
    mesh.material = Array.isArray(mesh.material)
      ? mesh.material.map((m) => m.clone())
      : mesh.material.clone();
  });
  return made;
}
