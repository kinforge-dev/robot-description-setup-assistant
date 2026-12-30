/**
 * Parts turned on their flange, on the website. It has the files of each assembly only as they
 * come, so the page turns them as the app does (Assembly.xacro in rdsa/rdsa/assembly): a link
 * <part>_turn between the part and the flange below it. The package keeps its xacro file, the
 * pinned sources and assembly.json. turnCases.json, written by rdsa/test/test_hosted.py, keeps
 * the two the same.
 */
import { unzipFiles } from "./zip";

/** As Python's f"{x:.6g}", which the app writes. */
export function pythonG(x: number, digits = 6): string {
  if (x === 0) return Object.is(x, -0) ? "-0" : "0";
  const [mantissa, power] = x.toExponential(digits - 1).split("e");
  const exponent = Number(power);
  const trim = (text: string) => (text.includes(".") ? text.replace(/\.?0+$/, "") : text);
  if (exponent < -4 || exponent >= digits) {
    const sign = exponent < 0 ? "-" : "+";
    return `${trim(mantissa)}e${sign}${String(Math.abs(exponent)).padStart(2, "0")}`;
  }
  return trim(x.toFixed(digits - 1 - exponent));
}

/** As the app keeps a turn: from -180 up to 180 degrees. */
export const normalDegrees = (degrees: number) => ((((degrees + 180) % 360) + 360) % 360) - 180;

const yawOf = (degrees: number) => pythonG(normalDegrees(degrees) * (Math.PI / 180));

/** The links of a part, from the file of the part alone. */
export function partLinks(alone: string): Set<string> {
  const robot = new DOMParser().parseFromString(alone, "application/xml").documentElement;
  const names = [...robot.children]
    .filter((e) => e.tagName === "link")
    .map((e) => e.getAttribute("name") ?? "");
  return new Set(names.filter((name) => name !== "world"));
}

const childLink = (joint: Element, tag: string) =>
  [...joint.children].find((e) => e.tagName === tag)?.getAttribute("link") ?? "";

/** The joints that hold the part, and the link they hang from: the flange below. */
function mounts(robot: Element, links: Set<string>): { parent: string; joints: Element[] } {
  const joints = [...robot.children].filter(
    (e) =>
      e.tagName === "joint" &&
      links.has(childLink(e, "child")) &&
      !links.has(childLink(e, "parent")),
  );
  const parents = new Set(joints.map((j) => childLink(j, "parent")));
  if (parents.size !== 1) throw new Error("the page cannot find the flange that holds this part");
  return { parent: [...parents][0], joints };
}

export interface Turn {
  id: string; // of the part
  degrees: number;
  links: Set<string>; // of the part alone
  offset?: readonly number[]; // x, y, z in mm, roll and pitch in degrees (#218)
}

const moved = (turn: Turn) => (turn.offset ?? []).some((v) => v !== 0);
const live = (turns: Turn[]) => turns.filter((t) => normalDegrees(t.degrees) !== 0 || moved(t));

/** The origin of the link <part>_turn, as Assembly.xacro writes it. */
function originOf(turn: Turn): { xyz: string; rpy: string } {
  const [x = 0, y = 0, z = 0, roll = 0, pitch = 0] = turn.offset ?? [];
  const angle = (degrees: number) => pythonG(normalDegrees(degrees) * (Math.PI / 180) + 0);
  return {
    xyz: [x, y, z].map((v) => pythonG(v / 1000 + 0)).join(" "),
    rpy: [angle(roll), angle(pitch), yawOf(turn.degrees)].join(" "),
  };
}

/** The URDF with these parts turned. "parent" is the flange below each, in the URDF. */
export function turnUrdf(urdf: string, turns: Turn[]): { urdf: string; parents: string[] } {
  const doc = new DOMParser().parseFromString(urdf, "application/xml");
  const robot = doc.documentElement;
  const parents: string[] = [];
  for (const turn of live(turns)) {
    const { parent, joints } = mounts(robot, turn.links);
    parents.push(parent);
    const turned = `${turn.id}_turn`;
    for (const joint of joints) {
      [...joint.children].find((e) => e.tagName === "parent")?.setAttribute("link", turned);
    }
    const link = doc.createElement("link");
    link.setAttribute("name", turned);
    const joint = doc.createElement("joint");
    joint.setAttribute("name", `${turned}_joint`);
    joint.setAttribute("type", "fixed");
    for (const [tag, attributes] of [
      ["parent", { link: parent }],
      ["child", { link: turned }],
      ["origin", originOf(turn)],
    ] as const) {
      const element = doc.createElement(tag);
      for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
      joint.append(element);
    }
    robot.append(link, joint);
  }
  const text = new XMLSerializer().serializeToString(doc);
  return { urdf: text.startsWith("<?xml") ? text : `<?xml version="1.0"?>\n${text}\n`, parents };
}

const PREFIX = "$(arg prefix)";

/** The xacro file of the app with these parts turned. The parents are those of turnUrdf. */
export function turnXacro(xacro: string, turns: Turn[], parents: string[]): string {
  const lines = xacro.split("\n");
  live(turns).forEach((turn, n) => {
    const parent = parents[n] === "world" ? "world" : `${PREFIX}${parents[n]}`;
    const holds = (line: string) =>
      line === `      parent="${parent}"` ||
      line === `      parent="${parent}">` ||
      line === `    <parent link="${parent}"/>`;
    // The tool point of a gripper hangs from the same flange, and turns with it (#215).
    const tcp = (i: number) => lines[i - 1] === `  <joint name="${PREFIX}${turn.id}_tcp_joint" type="fixed">`;
    const found = lines.flatMap((line, i) => (holds(line) && !tcp(i) ? [i] : []));
    if (found.length !== 1) throw new Error(`the page cannot turn ${turn.id} in the xacro file`);
    const [at] = found;
    const tcpAt = lines.findIndex((line, i) => holds(line) && tcp(i));
    // The block of the part starts with an empty line, then the link at its end if it has one.
    let start = at;
    while (start > 0 && !lines[start].startsWith("  <xacro:")) start--;
    const turned = `${PREFIX}${turn.id}_turn`;
    if (lines[start - 2] === `  <link name="${PREFIX}${turn.id}_end"/>`) start -= 2;
    if (lines[start - 1] !== "") throw new Error(`the page cannot turn ${turn.id} in the xacro file`);
    lines[at] = lines[at].replace(`"${parent}"`, `"${turned}"`);
    if (tcpAt >= 0) lines[tcpAt] = `    <parent link="${turned}"/>`;
    lines.splice(
      start - 1,
      0,
      "",
      `  <link name="${turned}"/>`,
      `  <joint name="${turned}_joint" type="fixed">`,
      `    <parent link="${parent}"/>`,
      `    <child link="${turned}"/>`,
      `    <origin xyz="${originOf(turn).xyz}" rpy="${originOf(turn).rpy}"/>`,
      "  </joint>",
    );
  });
  return lines.join("\n");
}

/** As assembly.json of the app has it: roll and pitch from -180 up to 180 degrees. */
function offsetOf(turn: Turn): number[] {
  const [x = 0, y = 0, z = 0, roll = 0, pitch = 0] = turn.offset ?? [];
  return [x, y, z, normalDegrees(roll), normalDegrees(pitch)].map((v) => v + 0);
}

interface Recipe {
  revision: string | null;
  parts: { id: string; turn_degrees: number; offset?: number[] }[];
  checks: { links: number; joints: number };
}

/**
 * The package of the website, with these parts turned. Its revision is null: that names a model
 * of the app, which the website has not expanded with xacro.
 */
export async function turnPackage(
  zip: Uint8Array,
  turns: Turn[],
): Promise<Record<string, Uint8Array | string>> {
  const files = await unzipFiles(zip);
  const named = (end: string) => {
    const name = Object.keys(files).find((path) => path.endsWith(end));
    if (!name) throw new Error(`the package has no ${end}`);
    return name;
  };
  const text = (name: string) => new TextDecoder().decode(files[name]);
  const recipeName = named("/assembly.json");
  const recipe = JSON.parse(text(recipeName)) as Recipe & { id: string };
  const urdfName = named(`/urdf/${recipe.id}.urdf`);
  const xacroName = named(`/urdf/${recipe.id}.urdf.xacro`);
  const { urdf, parents } = turnUrdf(text(urdfName), turns);
  const out: Record<string, Uint8Array | string> = { ...files };
  out[urdfName] = urdf;
  out[xacroName] = turnXacro(text(xacroName), turns, parents);
  const count = live(turns).length;
  const degrees = new Map(live(turns).map((t) => [t.id, normalDegrees(t.degrees)]));
  const offsets = new Map(live(turns).map((t) => [t.id, offsetOf(t)]));
  out[recipeName] =
    JSON.stringify(
      {
        ...recipe,
        revision: null,
        parts: recipe.parts.map((part) => ({
          ...part,
          turn_degrees: degrees.get(part.id) ?? 0,
          offset: offsets.get(part.id) ?? [0, 0, 0, 0, 0],
        })),
        checks: {
          ...recipe.checks,
          links: recipe.checks.links + count,
          joints: recipe.checks.joints + count,
        },
      },
      null,
      2,
    ) + "\n";
  return out;
}
