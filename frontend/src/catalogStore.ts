/**
 * The whole list of each kind of part, asked for once while the page is open (#211). The
 * Builder needs them each time it opens, and the reload of a saved assembly needs them too.
 * A list that failed is asked for again next time.
 */
import { filterRobots, type PartType, type RobotConfig } from "./api";

const lists = new Map<PartType, Promise<RobotConfig[]>>();

export function partsOfType(type: PartType): Promise<RobotConfig[]> {
  let list = lists.get(type);
  if (!list) {
    list = filterRobots({ type });
    lists.set(type, list);
    list.catch(() => lists.delete(type));
  }
  return list;
}

/** For tests: the next call asks the app again. */
export function forgetCatalog(): void {
  lists.clear();
}
