/**
 * The answers of the server, for the website that has none. rdsa/rdsa/hosted writes these files.
 * Only the search runs here.
 */
import type {
  PackageSource,
  PartIds,
  PartOffsets,
  PartTurns,
  RobotConfig,
  RobotFilter,
  SortBy,
  UrdfResponse,
} from "./api";
import { passedOn } from "./compat";
import { partLinks, turnPackage, turnUrdf, type Turn } from "./hostedTurns";
import { assemblyName, FLOOR_UP, isMoved } from "./parts";
import { BASE } from "./site";
import { zipFiles } from "./zip";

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
    return sortParts((await catalog).filter((robot) => matches(robot, filter)), filter.sort_by);
  } catch (error) {
    catalog = null; // "Try again" loads it again
    throw error;
  }
}

/** The id of an assembly, as in rdsa/rdsa/assembly. */
const assemblyId = (ids: PartIds) => assemblyName(ids);

async function file(url: string, fetchImpl: typeof fetch): Promise<Response> {
  const resp = await fetchImpl(url);
  if (!resp.ok) throw new Error(`fetch ${url} failed: ${resp.status}`);
  return resp;
}

let known: Promise<Record<string, PackageSource>> | null = null;

/** data/sources.json, read once. */
export function sources(fetchImpl: typeof fetch): Promise<Record<string, PackageSource>> {
  known ??= file(`${BASE}data/sources.json`, fetchImpl).then(
    (resp) => resp.json() as Promise<Record<string, PackageSource>>,
  );
  known.catch(() => (known = null)); // to try again
  return known;
}

const urdfUrl = (ids: PartIds) => `${BASE}data/models/${assemblyId(ids)}.urdf`;

/** The parts turned, each with its links, from the file of the part alone. */
async function turnsOf(
  ids: PartIds,
  turns: PartTurns,
  fetchImpl: typeof fetch,
  offsets: PartOffsets = {},
): Promise<Turn[]> {
  const kinds = FLOOR_UP.filter((t) => ids[t] && (turns[t] || isMoved(offsets[t])));
  return Promise.all(
    kinds.map(async (type) => {
      const alone = await (await file(urdfUrl({ [type]: ids[type] }), fetchImpl)).text();
      const offset = offsets[type];
      return {
        id: ids[type]!,
        degrees: turns[type] ?? 0,
        links: partLinks(alone),
        ...(isMoved(offset) && { offset }),
      };
    }),
  );
}

/** The website turns parts itself, as the app would: see hostedTurns.ts. */
export async function fetchUrdf(
  ids: PartIds,
  fetchImpl: typeof fetch = fetch,
  turns: PartTurns = {},
  offsets: PartOffsets = {},
): Promise<UrdfResponse> {
  const urdf = await (await file(urdfUrl(ids), fetchImpl)).text();
  const turned = await turnsOf(ids, turns, fetchImpl, offsets);
  return {
    urdf_xml: turned.length ? turnUrdf(urdf, turned).urdf : urdf,
    mesh_base: `${BASE}meshes`,
  };
}

export const packageUrl = (ids: PartIds) =>
  `${BASE}data/models/${assemblyId(ids)}_bringup.zip`;

/** Whether the package is a file of the website as it is, or one this page changes. */
export const turnsAny = (ids: PartIds, turns: PartTurns, offsets: PartOffsets = {}) =>
  FLOOR_UP.some((t) => ids[t] && (turns[t] || isMoved(offsets[t])));

/** The package of the website, with the parts turned in its xacro file and URDF. */
export async function turnedPackage(
  ids: PartIds,
  turns: PartTurns,
  fetchImpl: typeof fetch = fetch,
  offsets: PartOffsets = {},
): Promise<{ name: string; zip: Blob }> {
  const url = packageUrl(ids);
  const zip = new Uint8Array(await (await file(url, fetchImpl)).arrayBuffer());
  const name = url.slice(url.lastIndexOf("/") + 1);
  return { name, zip: zipFiles(await turnPackage(zip, await turnsOf(ids, turns, fetchImpl, offsets))) };
}

export const imageUrl = (id: string) => `${BASE}data/robots/${id}/image.webp`;

/** Only letters and digits count, so "m10ia" finds "M-10iA". */
const plain = (text: string) => text.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");

/** A value that is not known (zero) is in no range. */
function within(value: number, low?: number, high?: number): boolean {
  if (low === undefined && high === undefined) return true;
  return value > 0 && value >= (low ?? 0) && value <= (high ?? Infinity);
}

/** The same as Filter in rdsa/rdsa/catalog. Both are tested with filterCases.json. */
const SORTED = { payload: "payload_kg", reach: "reach_mm" } as const;

/**
 * As the server sorts (rdsa/rdsa/catalog Catalog.find): the largest first, the unknown (zero)
 * last, and equal values in the order of the catalog (#222).
 */
export function sortParts(parts: RobotConfig[], sortBy: SortBy | "" | undefined): RobotConfig[] {
  if (!sortBy) return parts;
  const field = SORTED[sortBy];
  return [...parts].sort((a, b) => b.specifications[field] - a.specifications[field]);
}

export function matches(robot: RobotConfig, filter: RobotFilter): boolean {
  const specs = robot.specifications;
  const text = [robot.display_name, robot.id, robot.category, robot.description]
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
    (!filter.verified_on || passedOn(robot, filter.verified_on)) &&
    (filter.search_text ?? "")
      .split(/\s+/)
      .every((word) => text.includes(plain(word)))
  );
}
