import * as hosted from "./hosted";
import { HOSTED } from "./site";

export type PartType = "arm" | "end_effector" | "base";

export interface RobotSpecifications {
  degrees_of_freedom: number;
  payload_kg: number;
  reach_mm: number;
  weight_kg: number;
  repeatability_mm: number;
  collaborative: boolean;
}

export interface RobotConfig {
  id: string;
  display_name: string;
  category: string;
  // Optional so that tests can leave them out; the API always sends them.
  type?: PartType;
  description?: string;
  specifications?: RobotSpecifications;
}

export interface CategoryInfo {
  id: string;
  display_name: string;
  website?: string;
  types: PartType[]; // what the brand has in the catalog
}

/** The ids of the parts of an assembly. One part alone works too. */
export type PartIds = Partial<Record<PartType, string>>;

export interface RobotFilter {
  type?: string;
  category?: string;
  min_payload?: number;
  max_payload?: number;
  min_reach?: number;
  max_reach?: number;
  degrees_of_freedom?: number;
  collaborative_only?: boolean;
  search_text?: string;
}

export interface UrdfResponse {
  urdf_xml: string;
  mesh_base: string;
  error?: string;
}

async function getJson<T>(url: string, fetchImpl: typeof fetch): Promise<T> {
  const resp = await fetchImpl(url);
  if (!resp.ok) throw new Error(`fetch ${url} failed: ${resp.status}`);
  return (await resp.json()) as T;
}

export function fetchRobots(
  fetchImpl: typeof fetch = fetch,
): Promise<RobotConfig[]> {
  return getJson<RobotConfig[]>("/api/robots", fetchImpl);
}

export function fetchCategories(
  fetchImpl: typeof fetch = fetch,
): Promise<CategoryInfo[]> {
  if (HOSTED) return getJson(hosted.CATEGORIES_URL, fetchImpl);
  return getJson<CategoryInfo[]>("/api/categories", fetchImpl);
}

export async function filterRobots(
  filter: RobotFilter,
  fetchImpl: typeof fetch = fetch,
): Promise<RobotConfig[]> {
  if (HOSTED) return hosted.findRobots(filter, fetchImpl);
  const resp = await fetchImpl("/api/robots/filter", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(filter),
  });
  if (!resp.ok) throw new Error(`fetch /api/robots/filter failed: ${resp.status}`);
  return (await resp.json()) as RobotConfig[];
}

export interface RobotPage {
  items: RobotConfig[];
  total: number;
}

/**
 * Server-side filtered + paginated catalog fetch. An empty filter returns the
 * whole catalog, one page at a time. `total` comes from the X-Total-Count header.
 */
export async function filterRobotsPage(
  filter: RobotFilter,
  offset: number,
  limit: number,
  fetchImpl: typeof fetch = fetch,
): Promise<RobotPage> {
  if (HOSTED) {
    const found = await hosted.findRobots(filter, fetchImpl);
    return { items: found.slice(offset, offset + limit), total: found.length };
  }
  const resp = await fetchImpl(
    `/api/robots/filter?offset=${offset}&limit=${limit}`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(filter),
    },
  );
  if (!resp.ok) throw new Error(`fetch /api/robots/filter failed: ${resp.status}`);
  const items = (await resp.json()) as RobotConfig[];
  const total = Number(resp.headers.get("X-Total-Count") ?? items.length);
  return { items, total };
}

/** Always in the same order, so that the same assembly has the same address. */
function assemblyUrl(what: "urdf" | "package", ids: PartIds): string {
  const query = new URLSearchParams();
  for (const type of ["arm", "end_effector", "base"] as const) {
    const id = ids[type];
    if (id) query.set(type, id);
  }
  return `/api/assembly/${what}?${query}`;
}

export function fetchUrdf(
  ids: PartIds,
  fetchImpl: typeof fetch = fetch,
): Promise<UrdfResponse> {
  if (HOSTED) return hosted.fetchUrdf(ids, fetchImpl);
  return getJson<UrdfResponse>(assemblyUrl("urdf", ids), fetchImpl);
}

export function imageUrl(robotId: string): string {
  return HOSTED ? hosted.imageUrl(robotId) : `/api/robots/${robotId}/image`;
}

export function packageUrl(ids: PartIds): string {
  return HOSTED ? hosted.packageUrl(ids) : assemblyUrl("package", ids);
}
