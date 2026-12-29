/**
 * Extract a human-readable mesh file name from a mesh URL, for reporting which
 * meshes failed to load (e.g. a 413 when the asset exceeds the server size cap).
 *
 * "/meshes/motoman_gp7_support/meshes/visual/link_1.stl"
 *   -> "link_1.stl"
 * Query strings and hash fragments are stripped. A URL with no path segment
 * falls back to the original string.
 */
export function meshNameFromUrl(url: string): string {
  const noQuery = url.split(/[?#]/)[0];
  const segments = noQuery.split("/").filter(Boolean);
  return segments.length > 0 ? segments[segments.length - 1] : url;
}

/**
 * The names to report for the meshes that failed, one per file. A name that two of
 * them share, such as base_link.stl of an arm and of a gripper, is given as its path.
 */
export function missingMeshNames(urls: string[]): string[] {
  const paths = [...new Set(urls.map((url) => url.split(/[?#]/)[0]))];
  const names = paths.map(meshNameFromUrl);
  return paths.map((path, i) =>
    names.indexOf(names[i]) === names.lastIndexOf(names[i]) ? names[i] : path,
  );
}
