/** The mesh files of custom parts, in the browser only. Apart from customMesh.ts, so that
 * keeping them needs no three.js (#195). */
import type { CustomPart } from "./custom";

/** "<part id>/<path>" -> the file. */
export const files = new Map<string, Blob>();

export function registerMeshes(part: CustomPart): void {
  for (const file of part.files) files.set(`${part.id}/${file.path}`, file.data);
}

export function forgetMeshes(part: CustomPart): void {
  for (const file of part.files) files.delete(`${part.id}/${file.path}`);
}
