import * as hosted from "./hosted";
import { withPose } from "./packagePose";
import { ID_ORDER, isMoved, type Offset } from "./parts";
import type { Pose } from "./pose";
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
  type: PartType;
  description: string;
  specifications: RobotSpecifications;
  flange: string; // the link that the next part goes on
  flange_rpy: string; // turns the next part, if the z axis of the flange does not point out
  tcp: string; // of a gripper: its tool point "x y z" in metres from where it is mounted, or ""
  custom?: boolean; // the user's own part, which only this browser has
  compatibility?: CompatibilityBadge[]; // results per profile, only for tested parts (#324)
}

/** One result of a part on one profile (#324). Not vendor approval or certification. */
export interface CompatibilityBadge {
  profile: string; // such as ros2-jazzy
  label: string; // such as ROS 2 Jazzy
  status: "pass" | "fail" | "unknown" | "not_run" | "stale" | "claimed";
  version: string; // the target version the result is for
  date?: string;
  scenario?: string;
  verifier?: string;
  evidence?: string;
  revision?: string; // the component revision the result is for
  reason?: string; // why it is stale, unknown, claimed or not run
}

export interface CategoryInfo {
  id: string;
  display_name: string;
  website: string;
  types: PartType[]; // what the brand has in the catalog
}

/** Where the files of a package come from, and their terms. Empty where it is not known. */
export interface PackageSource {
  package: string;
  license: string; // as its package.xml says, such as BSD-3-Clause
  repository: string;
  commit: string;
}

/** The ids of the parts of an assembly. One part alone works too. */
export type PartIds = Partial<Record<PartType, string>>;

/** Degrees by kind of part: how far each is turned about the flange below it. */
export type PartTurns = Partial<Record<PartType, number>>;

/** By kind of part: where it sits on the flange below it (#218). See Offset in parts.ts. */
export type PartOffsets = Partial<Record<PartType, Offset>>;

export interface RobotFilter {
  type?: PartType;
  category?: string;
  min_payload?: number;
  max_payload?: number;
  min_reach?: number;
  max_reach?: number;
  degrees_of_freedom?: number;
  collaborative_only?: boolean;
  search_text?: string;
  sort_by?: SortBy; // else the order of the catalog: by kind, brand and model
  verified_on?: string; // a profile, such as ros2-jazzy, that the part passed on (#324)
}

/** The largest first, the unknown last. */
export type SortBy = "payload" | "reach";

export interface UrdfResponse {
  urdf_xml: string;
  mesh_base: string;
  revision?: string; // names exactly this model. The website has files, which never change
  error?: string;
  frames?: { link: string; kind: "flange" | "mount" }[]; // of an assembly that the browser joined
}

/** What went wrong, for the page: the message of an error, without "Error: ". */
export const reason = (error: unknown) => (error instanceof Error ? error.message : String(error));

/** The reason the app gives for a refusal: FastAPI's detail, a text or a list of problems. */
async function refusal(resp: Response): Promise<string> {
  let detail: unknown;
  try {
    detail = (await resp.json())?.detail;
  } catch {
    detail = null; // no JSON, such as the page of a proxy
  }
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail.map((d: { msg?: unknown }) => String(d?.msg ?? d)).join("; ");
  }
  return `the app answered ${resp.status}`;
}

async function getJson<T>(url: string, fetchImpl: typeof fetch): Promise<T> {
  const resp = await fetchImpl(url);
  if (!resp.ok) throw new Error(await refusal(resp));
  return (await resp.json()) as T;
}

/** Where the files of a package come from. */
export async function fetchSource(
  name: string,
  fetchImpl: typeof fetch = fetch,
): Promise<PackageSource> {
  if (HOSTED) {
    const found = (await hosted.sources(fetchImpl))[name];
    if (!found) throw new Error(`nothing is known of ${name}`);
    return found;
  }
  return getJson<PackageSource>(`/api/sources/${encodeURIComponent(name)}`, fetchImpl);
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
  return (await postFilter(filter, "", fetchImpl)).json() as Promise<RobotConfig[]>;
}

/** The answer of the app to a filter, or the reason it refused. */
async function postFilter(
  filter: RobotFilter,
  query: string,
  fetchImpl: typeof fetch,
): Promise<Response> {
  const resp = await fetchImpl(`/api/robots/filter${query}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(filter),
  });
  if (!resp.ok) throw new Error(await refusal(resp));
  return resp;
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
  const resp = await postFilter(filter, `?offset=${offset}&limit=${limit}`, fetchImpl);
  const items = (await resp.json()) as RobotConfig[];
  const total = Number(resp.headers.get("X-Total-Count") ?? items.length);
  return { items, total };
}

/** Always in the same order, so that the same assembly has the same address. */
function assemblyUrl(
  what: "urdf" | "package",
  ids: PartIds,
  turns: PartTurns = {},
  offsets: PartOffsets = {},
): string {
  const query = new URLSearchParams();
  for (const type of ID_ORDER) {
    const id = ids[type];
    if (id) query.set(type, id);
  }
  for (const type of ID_ORDER) {
    const degrees = turns[type];
    if (ids[type] && degrees) query.set(`${type}_turn`, String(degrees));
  }
  for (const type of ID_ORDER) {
    const offset = offsets[type];
    if (ids[type] && isMoved(offset)) query.set(`${type}_offset`, offset!.join(","));
  }
  return `/api/assembly/${what}?${query}`;
}

/** The app turns the parts itself. The website turns its file of the assembly in the page. */
export function fetchUrdf(
  ids: PartIds,
  fetchImpl: typeof fetch = fetch,
  turns: PartTurns = {},
  offsets: PartOffsets = {},
): Promise<UrdfResponse> {
  if (HOSTED) return hosted.fetchUrdf(ids, fetchImpl, turns, offsets);
  return getJson<UrdfResponse>(assemblyUrl("urdf", ids, turns, offsets), fetchImpl);
}

export function imageUrl(robotId: string): string {
  return HOSTED ? hosted.imageUrl(robotId) : `/api/robots/${robotId}/image`;
}

/** With a revision, the app gives the package only of exactly that model. */
export function packageUrl(
  ids: PartIds,
  revision?: string,
  turns: PartTurns = {},
  offsets: PartOffsets = {},
): string {
  if (HOSTED) return hosted.packageUrl(ids);
  const url = assemblyUrl("package", ids, turns, offsets);
  return revision ? `${url}&revision=${revision}` : url;
}

/** The files of the robot have changed since the model was shown. */
export class ModelChanged extends Error {}

/** Get a package, and give it to the user as a file. Nothing is saved if the app refuses. */
export async function downloadPackage(
  url: string,
  fetchImpl: typeof fetch = fetch,
  pose?: Pose, // that the sliders start in
): Promise<void> {
  const resp = await fetchImpl(url);
  if (!resp.ok) {
    const why = await refusal(resp);
    throw resp.status === 409 ? new ModelChanged(why) : new Error(why);
  }
  const name = /filename="([^"]+)"/.exec(resp.headers.get("Content-Disposition") ?? "")?.[1];
  const zip = await resp.blob();
  // A file of the website has no header: its own name then.
  const own = /([^/?]+\.zip)$/.exec(url)?.[1];
  saveFile(pose ? await withPose(zip, pose) : zip, name ?? own ?? "package.zip");
}

/** Give the user this file, as a download. */
export function saveFile(blob: Blob, name: string): void {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000); // after the browser has it
}

/** Whether the website changes its package in the page, because a part is turned. */
export const changedHere = (ids: PartIds, turns: PartTurns, offsets: PartOffsets = {}) =>
  HOSTED && hosted.turnsAny(ids, turns, offsets);

/** The package of the website with the parts turned, as the app would give it. */
export async function downloadTurnedPackage(
  ids: PartIds,
  turns: PartTurns,
  fetchImpl: typeof fetch = fetch,
  pose?: Pose,
  offsets: PartOffsets = {},
): Promise<void> {
  const { name, zip } = await hosted.turnedPackage(ids, turns, fetchImpl, offsets);
  saveFile(pose ? await withPose(zip, pose) : zip, name);
}
