/**
 * The address of what the page shows, after the # (#214): so that a link shows a colleague the
 * same robot or assembly, and Back and Forward work. After the #, because the website is a
 * folder of files on GitHub Pages, with its own base path.
 *
 *   #/catalog?type=arm&q=ur&sort=reach   the catalog with its filters
 *   #/robot/ur5e?type=arm&q=ur           one robot, over the catalog
 *   #/build?arm=ur5e&end_effector=robotiq_2f85&turn.robotiq_2f85=90
 *   #/designer                           the Robot Designer, with nothing of what is open in it
 *   #/designer/compare                   its comparison of two revisions (#313), without the files
 *   #/doctor                             Robot Doctor (#311); the file stays in the browser
 *   #/workcell                           the workcell designer (#328); the scene stays in the browser
 *   #/track                              A recorded TCP path against the model (#330)
 *
 * The user's own parts are only in their browser, so a link does not name them (#319): their ids
 * hold the name the user gave, and a link is text that leaves the browser.
 */
import type { PartIds, PartType } from "./api";
import { ID_ORDER, isMoved, parseOffset, type Offset, type Offsets } from "./parts";
import { EMPTY_FORM, type FilterForm } from "./robotFilter";

export type LinkState =
  | { view: "start" }
  // The Robot Designer (#301): only the page. What is open in it stays in the browser, so a
  // link never carries a definition, an entity or the name of a local file.
  | { view: "designer"; compare?: boolean }
  | { view: "doctor" }
  | { view: "workcell" } // only the page: the scene is the user's and stays in the browser
  | { view: "track" }
  | { view: "catalog"; typeFilter: PartType | ""; filter: FilterForm; robot?: string }
  | {
      view: "builder";
      assembly: PartIds;
      turns: Record<string, number>;
      offsets?: Offsets; // by part id (#218)
    };

// The text fields of the form, by their name in the address.
const TEXT: [string, keyof FilterForm][] = [
  ["q", "searchText"],
  ["brand", "category"],
  ["min_payload", "minPayload"],
  ["max_payload", "maxPayload"],
  ["min_reach", "minReach"],
  ["max_reach", "maxReach"],
  ["axes", "dof"],
];
const SORTS = ["payload", "reach"] as const;
const ID = /^[a-z][a-z0-9_]*$/;
/** An id a link may hold: a catalog part, never one of the user's own (custom_<name>_<random>). */
export const shareable = (id: string | undefined): id is string =>
  !!id && ID.test(id) && !id.startsWith("custom_");

function filterQuery(typeFilter: PartType | "", filter: FilterForm): URLSearchParams {
  const query = new URLSearchParams();
  if (typeFilter) query.set("type", typeFilter);
  for (const [name, key] of TEXT) {
    const value = filter[key];
    if (typeof value === "string" && value.trim()) query.set(name, value.trim());
  }
  if (filter.collaborativeOnly) query.set("cobot", "1");
  if (filter.sort) query.set("sort", filter.sort);
  return query;
}

const withQuery = (path: string, query: URLSearchParams) => {
  const text = query.toString();
  return text ? `#/${path}?${text}` : `#/${path}`;
};

export function linkOf(state: LinkState): string {
  if (state.view === "start") return "#/";
  if (state.view === "designer") return state.compare ? "#/designer/compare" : "#/designer";
  if (state.view === "doctor") return "#/doctor";
  if (state.view === "workcell") return "#/workcell";
  if (state.view === "track") return "#/track";
  if (state.view === "catalog") {
    const query = filterQuery(state.typeFilter, state.filter);
    return withQuery(shareable(state.robot) ? `robot/${state.robot}` : "catalog", query);
  }
  const query = new URLSearchParams();
  const ids = ID_ORDER.flatMap((type) => {
    const id = state.assembly[type];
    return shareable(id) ? [[type, id] as const] : [];
  });
  for (const [type, id] of ids) query.set(type, id);
  for (const [, id] of ids) {
    const degrees = state.turns[id];
    if (degrees) query.set(`turn.${id}`, String(degrees));
  }
  for (const [, id] of ids) {
    const offset = state.offsets?.[id];
    if (isMoved(offset)) query.set(`at.${id}`, offset!.join(","));
  }
  return withQuery("build", query);
}

/** What an address shows, or null if it is no address of the page, such as no # at all. */
export function readLink(hash: string): LinkState | null {
  const match = /^#\/([^?]*)(?:\?(.*))?$/.exec(hash);
  if (!match) return null;
  const [, path, search = ""] = match;
  const query = new URLSearchParams(search);
  if (path === "") return { view: "start" };
  if (path === "designer") return { view: "designer" };
  if (path === "designer/compare") return { view: "designer", compare: true };
  if (path === "doctor") return { view: "doctor" };
  if (path === "workcell") return { view: "workcell" };
  if (path === "track") return { view: "track" };
  if (path === "build") {
    const assembly: PartIds = {};
    for (const type of ID_ORDER) {
      const id = query.get(type);
      if (shareable(id ?? undefined)) assembly[type] = id!;
    }
    const turns: Record<string, number> = {};
    for (const id of Object.values(assembly)) {
      const degrees = Number(query.get(`turn.${id}`));
      if (query.has(`turn.${id}`) && Number.isFinite(degrees) && degrees) turns[id] = degrees;
    }
    const offsets: Record<string, Offset> = {};
    for (const id of Object.values(assembly)) {
      const offset = parseOffset(query.get(`at.${id}`) ?? "");
      if (offset && isMoved(offset)) offsets[id] = offset;
    }
    return { view: "builder", assembly, turns, ...(Object.keys(offsets).length && { offsets }) };
  }
  const named = /^robot\/([a-z][a-z0-9_]*)$/.exec(path)?.[1];
  const robot = shareable(named) ? named : undefined;
  if (path !== "catalog" && !named) return null;
  const type = query.get("type");
  const sort = query.get("sort");
  const filter: FilterForm = {
    ...EMPTY_FORM,
    ...Object.fromEntries(TEXT.flatMap(([name, key]) => {
      const value = query.get(name);
      return value ? [[key, value]] : [];
    })),
    collaborativeOnly: query.get("cobot") === "1",
    sort: SORTS.find((s) => s === sort) ?? "",
  };
  return {
    view: "catalog",
    typeFilter: ID_ORDER.find((t) => t === type) ?? "",
    filter,
    ...(robot && { robot }),
  };
}
