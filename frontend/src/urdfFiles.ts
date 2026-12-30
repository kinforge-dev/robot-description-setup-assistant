/** The URDF alone, or with its meshes beside it, for tools without ROS (#216). */
import { CUSTOM_PACKAGE } from "./custom";
import { files as customFiles } from "./meshFiles";
import { resolvePackageUrl } from "./meshUrl";

const MESH = /(<mesh\b[^>]*\bfilename=")package:\/\/([^"]+)"/g;
// The pictures that a COLLADA file names, relative to it.
const TEXTURE = /<init_from>\s*([^<\s]+)\s*<\/init_from>/g;

/** "<package>/<path>" of each mesh, once. */
export function meshesOf(urdf: string): string[] {
  return [...new Set([...urdf.matchAll(MESH)].map((m) => m[2]))];
}

async function get(url: string, what: string, fetchImpl: typeof fetch): Promise<Uint8Array> {
  const resp = await fetchImpl(url);
  if (!resp.ok) throw new Error(`${what} could not be loaded (${resp.status})`);
  return new Uint8Array(await resp.arrayBuffer());
}

/**
 * Path -> content: "<name>/<name>.urdf", and each mesh at "<name>/meshes/<package>/<path>",
 * where the URDF points with a relative path. Needs the meshes as they are in their packages,
 * which only the app on a computer has.
 */
export async function urdfWithMeshes(
  urdf: string,
  meshBase: string,
  name: string,
  fetchImpl: typeof fetch = fetch,
): Promise<Record<string, Uint8Array | string>> {
  const out: Record<string, Uint8Array | string> = {};
  for (const mesh of meshesOf(urdf)) {
    const custom = mesh.startsWith(`${CUSTOM_PACKAGE}/`)
      ? customFiles.get(mesh.slice(CUSTOM_PACKAGE.length + 1))
      : undefined;
    const data = custom
      ? new Uint8Array(await custom.arrayBuffer())
      : await get(resolvePackageUrl(meshBase, `package://${mesh}`), mesh, fetchImpl);
    out[`${name}/meshes/${mesh}`] = data;
    if (!/\.dae$/i.test(mesh) || custom) continue;
    const folder = mesh.slice(0, mesh.lastIndexOf("/") + 1);
    for (const [, picture] of new TextDecoder().decode(data).matchAll(TEXTURE)) {
      if (/^[a-z]+:|^\//i.test(picture)) continue; // not beside the mesh
      const path = folder + picture;
      out[`${name}/meshes/${path}`] ??= await get(
        resolvePackageUrl(meshBase, `package://${path}`),
        path,
        fetchImpl,
      );
    }
  }
  out[`${name}/${name}.urdf`] = urdf.replace(MESH, '$1meshes/$2"');
  return out;
}
