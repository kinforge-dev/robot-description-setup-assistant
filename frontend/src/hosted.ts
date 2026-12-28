/**
 * The answers of the server, for the website that has none. rdsa/rdsa/hosted writes these files.
 * Only the search runs here.
 */
import type { PartIds, RobotConfig, RobotFilter, UrdfResponse } from "./api";
import { BASE } from "./site";

export const CATEGORIES_URL = `${BASE}data/categories.json`;

let catalog: Promise<RobotConfig[]> | null = null;

async function load(fetchImpl: typeof fetch): Promise<RobotConfig[]> {
  const resp = await fetchImpl(`${BASE}data/robots.json`);
  if (!resp.ok) throw new Error(`fetch the catalog failed: ${resp.status}`);
  return (await resp.json()) as RobotConfig[];
}

export async function findRobots(
  filter: RobotFilter,
  fetchImpl: typeof fetch = fetch,
): Promise<RobotConfig[]> {
  catalog ??= load(fetchImpl);
  try {
    return (await catalog).filter((robot) => matches(robot, filter));
  } catch (error) {
    catalog = null; // "Try again" loads it again
    throw error;
  }
}

/** The id of an assembly, as in rdsa/rdsa/assembly. */
const assemblyId = ({ arm, end_effector, base }: PartIds) =>
  [arm, end_effector, base].filter(Boolean).join("_");

export async function fetchUrdf(
  ids: PartIds,
  fetchImpl: typeof fetch = fetch,
): Promise<UrdfResponse> {
  const url = `${BASE}data/models/${assemblyId(ids)}.urdf`;
  const resp = await fetchImpl(url);
  if (!resp.ok) throw new Error(`fetch ${url} failed: ${resp.status}`);
  return { urdf_xml: await resp.text(), mesh_base: `${BASE}meshes` };
}

export const packageUrl = (ids: PartIds) =>
  `${BASE}data/models/${assemblyId(ids)}_bringup.zip`;

export const imageUrl = (id: string) => `${BASE}data/robots/${id}/image.webp`;

/** Only letters and digits count, so "m10ia" finds "M-10iA". */
const plain = (text: string) => text.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");

/** A value that is not known (zero) is in no range. */
function within(value: number, low?: number, high?: number): boolean {
  if (low === undefined && high === undefined) return true;
  return value > 0 && value >= (low ?? 0) && value <= (high ?? Infinity);
}

/** The same as Filter in rdsa/rdsa/catalog. Both are tested with filterCases.json. */
export function matches(robot: RobotConfig, filter: RobotFilter): boolean {
  const specs = robot.specifications;
  const text = [robot.display_name, robot.id, robot.category, robot.description ?? ""]
    .map(plain)
    .join("\n");
  return (
    (!filter.type || filter.type === robot.type) &&
    (!filter.category || filter.category === robot.category) &&
    within(specs?.payload_kg ?? 0, filter.min_payload, filter.max_payload) &&
    within(specs?.reach_mm ?? 0, filter.min_reach, filter.max_reach) &&
    (filter.degrees_of_freedom === undefined ||
      filter.degrees_of_freedom === specs?.degrees_of_freedom) &&
    (!filter.collaborative_only || !!specs?.collaborative) &&
    (filter.search_text ?? "")
      .split(/\s+/)
      .every((word) => text.includes(plain(word)))
  );
}
