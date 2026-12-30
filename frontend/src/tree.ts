/**
 * Checks that a URDF is one tree that starts at the link "world", as rdsa/rdsa/assembly/tree.py
 * does on the server. __tests__/treeCases.json keeps the two in step.
 */
const ROOT = "world";
const SHOWN = 5; // names in a message

const names = (list: string[]) =>
  list.slice(0, SHOWN).join(", ") + (list.length > SHOWN ? ` and ${list.length - SHOWN} more` : "");

function cycles(links: string[], parents: Map<string, string>): string[][] {
  const found: string[][] = [];
  const seen = new Set<string>();
  for (const start of links) {
    const path: string[] = [];
    let link = start;
    while (parents.has(link) && !seen.has(link)) {
      seen.add(link);
      path.push(link);
      link = parents.get(link)!;
    }
    const at = path.indexOf(link);
    if (at >= 0) found.push([link, ...path.slice(at).reverse()]);
  }
  return found;
}

/** What keeps this URDF from being one tree that starts at the link "world". */
export function treeProblems(urdf: string): string[] {
  const doc = new DOMParser().parseFromString(urdf, "application/xml");
  if (doc.getElementsByTagName("parsererror").length) return ["not XML"];
  const robot = doc.documentElement;
  const own = (tag: string) => Array.from(robot.children).filter((e) => e.nodeName === tag);
  const problems: string[] = [];
  const all = { link: own("link"), joint: own("joint") };
  for (const [kind, elements] of Object.entries(all)) {
    const found = elements.map((e) => e.getAttribute("name"));
    if (!found.every(Boolean)) problems.push(`a ${kind} has no name`);
    const counts = new Map<string, number>();
    for (const name of found) if (name) counts.set(name, (counts.get(name) ?? 0) + 1);
    for (const [name, count] of counts) {
      if (count > 1) problems.push(`more than one ${kind} is called ${name}`);
    }
  }
  const links = [...new Set(all.link.map((e) => e.getAttribute("name")).filter(Boolean))] as string[];
  const known = new Set(links);

  const jointsTo = new Map<string, string[]>(); // child link -> joints
  const parents = new Map<string, string>(); // child link -> parent link
  for (const joint of all.joint) {
    const name = joint.getAttribute("name");
    const ends: Record<string, string | null> = {};
    for (const end of ["parent", "child"]) {
      const node = Array.from(joint.children).find((e) => e.nodeName === end);
      const link = node?.getAttribute("link") ?? null;
      ends[end] = link;
      if (!link) problems.push(`joint ${name}: has no ${end} link`);
      else if (!known.has(link)) problems.push(`joint ${name}: ${end} link ${link} does not exist`);
    }
    const { parent, child } = ends;
    if (child && known.has(child)) {
      jointsTo.set(child, [...(jointsTo.get(child) ?? []), String(name)]);
      if (parent && known.has(parent) && !parents.has(child)) parents.set(child, parent);
    }
  }
  for (const [link, joints] of jointsTo) {
    if (joints.length > 1) problems.push(`link ${link} has ${joints.length} parents: ${names(joints)}`);
  }
  const loops = cycles(links, parents);
  problems.push(...loops.map((cycle) => `cycle: ${cycle.join(" -> ")}`));
  if (!known.has(ROOT)) return [...problems, `no link is called ${ROOT}`];
  const children = new Map<string, string[]>();
  for (const [child, parent] of parents) children.set(parent, [...(children.get(parent) ?? []), child]);
  const reached = new Set<string>();
  const toVisit = [ROOT];
  while (toVisit.length) {
    const link = toVisit.pop()!;
    if (reached.has(link)) continue;
    reached.add(link);
    toVisit.push(...(children.get(link) ?? []));
  }
  const inCycles = new Set(loops.flat());
  const loose = links.filter((link) => !reached.has(link) && !inCycles.has(link));
  if (loose.length) problems.push(`not connected to ${ROOT}: ${names(loose)}`);
  return problems;
}
