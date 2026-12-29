/**
 * Joins expanded parts into one robot, without xacro. For the browser and for Node.js.
 *
 * A recipe says what to join. Lengths are in metres, angles in radians (roll, pitch, yaw):
 *
 *   {version: 1, prefix: "", parts: [
 *     {id: "pedestal_small", revision: "…", parent: null, xyz: [0, 0, 0], rpy: [0, 0, 0]},
 *     {id: "ur3", revision: "…", parent: {part: "pedestal_small", frame: "mount_point"}, …}]}
 *
 * "parent: null" is the link "world". Frames are named without the prefix. The offset starts at the
 * parent frame, turned by the "flange_rpy" of the catalog, so z always points out of the flange.
 * It gets a link of its own, <id>_mount_link, because a macro can use its origin in another way:
 * robotiq_2f140 first turns by 90 degrees.
 */
export const VERSION = 1;

export class RecipeError extends Error {}

const ORDER = ["base", "arm", "end_effector"];
const escapeXml = (text) =>
  text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const unique = (values) => [...new Set(values)];
/** All tokens at once, so that no value is searched for tokens. */
const fill = (text, values) => text.replace(/@(\w+)@/g, (token, name) => values[name] ?? token);

/** What the page has now: one part of each kind, each on the flange of the one below. */
export function defaultRecipe(parts, offsets = {}, prefix = "") {
  const sorted = [...parts].sort((a, b) => ORDER.indexOf(a.type) - ORDER.indexOf(b.type));
  return {
    version: VERSION,
    prefix,
    parts: sorted.map((part, i) => ({
      id: part.id,
      revision: part.revision,
      parent: i ? { part: sorted[i - 1].id, frame: sorted[i - 1].flange } : null,
      xyz: [0, 0, 0],
      rpy: [0, 0, 0],
      ...offsets[part.id],
    })),
  };
}

function matrix([r, p, y]) {
  const [cr, sr, cp, sp, cy, sy] = [r, p, y].flatMap((a) => [Math.cos(a), Math.sin(a)]);
  return [
    [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
    [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
    [-sp, cp * sr, cp * cr],
  ];
}

function angles(m) {
  const pitch = Math.asin(Math.max(-1, Math.min(1, -m[2][0])));
  // Looking straight up or down, roll and yaw turn about the same axis.
  if (Math.abs(m[2][0]) > 1 - 1e-12) return [0, pitch, Math.atan2(-m[0][1], m[1][1])];
  return [Math.atan2(m[2][1], m[2][2]), pitch, Math.atan2(m[1][0], m[0][0])];
}

const isMoved = ({ xyz, rpy }) => [...xyz, ...rpy].some((value) => value !== 0);

/** The offset of the recipe, seen from the link of the parent. */
function origin(flangeRpy, { xyz, rpy }) {
  const turn = matrix(flangeRpy.split(/\s+/).map(Number));
  const offset = matrix(rpy);
  const both = turn.map((row) => [0, 1, 2].map((c) => row.reduce((s, v, k) => s + v * offset[k][c], 0)));
  const text = (values) => values.map((value) => String(value + 0)).join(" ");
  return {
    xyz: text(turn.map((row) => row.reduce((sum, v, k) => sum + v * xyz[k], 0))),
    rpy: text(angles(both)),
  };
}

function check(recipe, parts) {
  if (recipe.version !== VERSION) throw new RecipeError(`version ${recipe.version} is not known`);
  if (!/^\w*$/.test(recipe.prefix)) throw new RecipeError("the prefix has other signs than a-z, 0-9 and _");
  const seen = new Set();
  const names = { links: ["world"], joints: [] };
  for (const step of recipe.parts) {
    const part = parts[step.id];
    if (!part) throw new RecipeError(`there is no part ${step.id}`);
    if (seen.has(step.id)) throw new RecipeError(`${step.id} is there twice`);
    if (part.revision !== step.revision) throw new RecipeError(`${step.id} has changed since then`);
    if (step.parent && !seen.has(step.parent.part)) {
      throw new RecipeError(`${step.id} is on ${step.parent.part}, which is not below it`);
    }
    if (step.parent && !parts[step.parent.part].links.includes(`@prefix@${step.parent.frame}`)) {
      throw new RecipeError(`${step.parent.part} has no link ${step.parent.frame}`);
    }
    const numbers = [step.xyz, step.rpy];
    if (!numbers.every((v) => Array.isArray(v) && v.length === 3 && v.every(Number.isFinite))) {
      throw new RecipeError(`${step.id} has an offset that is not three numbers`);
    }
    seen.add(step.id);
    for (const kind of ["links", "joints"]) names[kind].push(...part[kind]);
    if (isMoved(step)) {
      names.links.push(`@prefix@${step.id}_mount_link`);
      names.joints.push(`@prefix@${step.id}_mount_joint`);
    }
  }
  // Each part is a tree, which was checked when it was written. So only names can collide.
  for (const [kind, all] of Object.entries(names)) {
    const twice = all.find((name, i) => all.indexOf(name) !== i);
    if (twice) throw new RecipeError(`${kind} with the same name: ${twice.replace("@prefix@", "")}`);
  }
  return names;
}

/** The text of every part, where "field" is "urdf" or "xacro". */
function joined(recipe, parts, field, prefix) {
  return recipe.parts.map((step) => {
    const below = step.parent && parts[step.parent.part];
    // Only the flange of the catalog is turned.
    const turned = below && step.parent.frame === below.flange ? below.flange_rpy : "0 0 0";
    const parent = step.parent ? `${prefix}${step.parent.frame}` : "world";
    if (!isMoved(step)) return fill(parts[step.id][field], { prefix, parent, xyz: "0 0 0", rpy: turned });
    const link = `${prefix}${step.id}_mount_link`;
    const { xyz, rpy } = origin(turned, step);
    return [
      `  <link name="${link}"/>`,
      `  <joint name="${prefix}${step.id}_mount_joint" type="fixed">`,
      `    <parent link="${parent}"/>`,
      `    <child link="${link}"/>`,
      `    <origin xyz="${xyz}" rpy="${rpy}"/>`,
      "  </joint>",
      fill(parts[step.id][field], { prefix, parent: link, xyz: "0 0 0", rpy: "0 0 0" }),
    ].join("\n");
  });
}

const first = (recipe, parts, types) =>
  recipe.parts.map((step) => parts[step.id]).sort((a, b) => types.indexOf(a.type) - types.indexOf(b.type));

export const idOf = (recipe, parts) =>
  first(recipe, parts, ["arm", "end_effector", "base"]).map((part) => part.id).join("_");

function titleOf(recipe, parts) {
  const names = recipe.parts.map((step) => parts[step.id]);
  const top = names.pop();
  const text = top.type === "end_effector" && names.length ? `${names.pop().name} with ${top.name}` : top.name;
  return [text, ...names.map((part) => part.name)].join(" on ");
}

export function composeUrdf(recipe, parts) {
  check(recipe, parts);
  return [
    '<?xml version="1.0" ?>',
    `<robot name="${idOf(recipe, parts)}">`,
    '<link name="world"/>',
    ...joined(recipe, parts, "urdf", recipe.prefix),
    "</robot>",
    "",
  ].join("\n");
}

function composeXacro(recipe, parts) {
  const used = recipe.parts.map((step) => parts[step.id]);
  return [
    '<?xml version="1.0"?>',
    `<!-- ${titleOf(recipe, parts).replaceAll("--", "- -")}. Written by the Robot Description Setup Assistant. -->`,
    `<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="${idOf(recipe, parts)}">`,
    `  <xacro:arg name="prefix" default="${recipe.prefix}"/>`,
    "",
    ...used.map((part) => `  ${part.include}`),
    "",
    '  <link name="world"/>',
    ...joined(recipe, parts, "xacro", "$(arg prefix)").map((text) => `\n${text}`),
    "</robot>",
    "",
  ].join("\n");
}

/** Path in the package -> content, the same files as rdsa/rdsa/export writes. */
export function packageFiles(recipe, parts, templates) {
  const names = check(recipe, parts);
  const used = recipe.parts.map((step) => parts[step.id]);
  const robot = idOf(recipe, parts);
  const title = titleOf(recipe, parts);
  const known = Object.assign({}, ...used.map((part) => part.packages));
  const own = unique(used.map((part) => part.package));
  const packages = [...own, ...Object.keys(known).filter((name) => !own.includes(name)).sort()];
  const sources = packages.map((name) => known[name]);
  const repositories = unique(sources.map((source) => source.repository).filter(Boolean));
  const main = used.find((part) => part.type === "arm") ?? used[0];
  const [distance, height] = main.view[used.some((part) => part.type === "base") ? "base" : "alone"];
  const values = {
    name: `${robot}_bringup`,
    robot,
    title,
    title_xml: escapeXml(title),
    depends: packages.map((name) => `  <exec_depend>${name}</exec_depend>`).join("\n"),
    packages: sources.map((source) => source.line).join("\n"),
    unpack: sources.some((source) => source.compressed) ? templates.unpack : "",
    distance,
    height,
  };
  const files = Object.fromEntries(
    Object.entries(templates.files).map(([path, text]) => [path, fill(text, values)]),
  );
  return {
    ...files,
    "dependencies.repos": [
      ...(repositories.length ? templates.repos : templates.no_repos),
      ...repositories,
      ...sources.map((source) => source.warning).filter(Boolean),
      "",
    ].join("\n"),
    [`urdf/${robot}.urdf.xacro`]: composeXacro(recipe, parts),
    [`urdf/${robot}.urdf`]: composeUrdf(recipe, parts),
    "assembly.json": `${JSON.stringify({ ...recipe, id: robot, title, links: names.links.length, joints: names.joints.length }, null, 2)}\n`,
  };
}

const CRC = Uint32Array.from({ length: 256 }, (_, n) => {
  for (let k = 0; k < 8; k++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1;
  return n;
});
const crc32 = (bytes) => ~bytes.reduce((crc, byte) => CRC[(crc ^ byte) & 255] ^ (crc >>> 8), -1) >>> 0;

async function deflate(bytes) {
  const stream = new Blob([bytes]).stream().pipeThrough(new CompressionStream("deflate-raw"));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

/** A zip file with these files in one folder. */
export async function zip(folder, files) {
  const encoder = new TextEncoder();
  const local = [];
  const central = [];
  let at = 0;
  let size = 0;
  for (const [path, text] of Object.entries(files)) {
    const name = encoder.encode(`${folder}/${path}`);
    const data = encoder.encode(text);
    const packed = await deflate(data);
    // Version 2.0, UTF-8 names, deflate, 1980-01-01, CRC, sizes, length of the name.
    const common = new DataView(new ArrayBuffer(26));
    [20, 0x800, 8, 0, 0x21].forEach((value, i) => common.setUint16(2 * i, value, true));
    [crc32(data), packed.length, data.length].forEach((value, i) => common.setUint32(10 + 4 * i, value, true));
    common.setUint16(22, name.length, true);
    const place = new DataView(new ArrayBuffer(14)); // of the file, after the comment and attributes
    place.setUint32(10, at, true);
    local.push(Uint8Array.of(0x50, 0x4b, 3, 4), common, name, packed);
    central.push(Uint8Array.of(0x50, 0x4b, 1, 2, 20, 0), common, place, name);
    at += 30 + name.length + packed.length;
    size += 46 + name.length;
  }
  const count = Object.keys(files).length;
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  [count, count].forEach((value, i) => end.setUint16(8 + 2 * i, value, true));
  [size, at].forEach((value, i) => end.setUint32(12 + 4 * i, value, true));
  return new Blob([...local, ...central, end], { type: "application/zip" });
}
