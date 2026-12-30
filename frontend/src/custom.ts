/**
 * Parts that the user brings: an arm as a URDF with its meshes, a gripper or a base as one mesh.
 * They stay in the browser. The browser joins them with parts of the catalog, which come as the
 * single-part models that the app or the website has anyway (see docs/custom-parts.md).
 */
import { treeProblems } from "./tree";
import type { PartType, RobotConfig } from "./api";

/** Mesh addresses of custom parts: package://rdsa_custom/<part id>/<file>. */
export const CUSTOM_PACKAGE = "rdsa_custom";

export const MESH_TYPES = [".stl", ".dae", ".obj"];

export type Vec3 = [number, number, number];

export interface CustomFile {
  path: string; // relative, with "/" between folders, such as "meshes/visual/link_1.stl"
  data: Blob;
}

interface CustomBase {
  id: string; // custom_<name>_<random>, so that a new part never has the name of an old one
  type: PartType;
  name: string;
  files: CustomFile[]; // the meshes
}

/** A gripper or a base: one mesh, and the frame where the next part goes. */
export interface MeshPart extends CustomBase {
  type: "end_effector" | "base";
  mesh: string; // path of the file in files
  scale: number; // 0.001 for a file in millimetres
  meshXyz: Vec3; // where the mesh sits in the link, in metres
  meshRpy: Vec3; // and how it is turned, in radians
  mountXyz: Vec3; // the frame for the next part: the top of a base, the tool point of a gripper
  mountRpy: Vec3;
  mass: number; // kg, 0 if not known
  size: Vec3; // of the box around the mesh, in metres, after scale and turn
  center: Vec3; // of that box, in the link
}

/** An arm: a URDF whose meshes are among the files. */
export interface ArmPart extends CustomBase {
  type: "arm";
  urdf: string; // with every mesh at package://rdsa_custom/<id>/<path>
  flange: string; // the link that the gripper goes on
}

export type CustomPart = MeshPart | ArmPart;

/** For the list of parts. */
export function customConfig(part: CustomPart): RobotConfig {
  const axes =
    part.type === "arm"
      ? (part.urdf.match(/<joint\b[^>]*\btype="(revolute|continuous|prismatic)"/g) ?? []).length
      : 0;
  return {
    id: part.id,
    display_name: part.name,
    category: "custom",
    type: part.type,
    description: "Your own part. It stays in this browser.",
    specifications: {
      degrees_of_freedom: axes,
      payload_kg: 0,
      reach_mm: 0,
      weight_kg: part.type === "arm" ? 0 : part.mass,
      repeatability_mm: 0,
      collaborative: false,
    },
    flange: flangeOf(part),
    flange_rpy: "0 0 0",
    tcp: "", // its own tool point is its flange
    custom: true,
  };
}

export function newId(name: string, random: () => number = Math.random): string {
  const slug =
    name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 30) || "part";
  return `custom_${slug}_${Math.floor(random() * 36 ** 4).toString(36).padStart(4, "0")}`;
}

const num = (n: number) => String(Number(n.toFixed(6)));
export const vec = (v: Vec3) => v.map(num).join(" ");

export function escapeXml(text: string): string {
  return text.replace(/[<>&"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

/** Six significant digits, as small as it is: a 10 g part has inertia near 1e-7 kg m². */
const physical = (n: number) => String(Number(n.toPrecision(6)));

/** A solid box of this mass, about its middle. */
function boxInertia(mass: number, [x, y, z]: Vec3): string {
  const k = mass / 12;
  return `<inertia ixx="${physical(k * (y * y + z * z))}" ixy="0" ixz="0" iyy="${physical(
    k * (x * x + z * z),
  )}" iyz="0" izz="${physical(k * (x * x + y * y))}"/>`;
}

/** The part alone, from the link "world" up, like a single part of the catalog. */
export function meshPartUrdf(part: MeshPart): string {
  const { id } = part;
  const link = `${id}_link`;
  const file = `package://${CUSTOM_PACKAGE}/${id}/${part.mesh}`;
  const scale = vec([part.scale, part.scale, part.scale]);
  const geometry = `<origin xyz="${vec(part.meshXyz)}" rpy="${vec(part.meshRpy)}"/>
      <geometry><mesh filename="${escapeXml(file)}" scale="${scale}"/></geometry>`;
  const inertial =
    part.mass > 0
      ? `
    <inertial>
      <origin xyz="${vec(part.center)}" rpy="0 0 0"/>
      <mass value="${physical(part.mass)}"/>
      ${boxInertia(part.mass, part.size)}
    </inertial>`
      : "";
  return `<?xml version="1.0"?>
<robot name="${id}">
  <link name="world"/>
  <joint name="${id}_mount" type="fixed">
    <parent link="world"/>
    <child link="${link}"/>
    <origin xyz="0 0 0" rpy="0 0 0"/>
  </joint>
  <link name="${link}">
    <visual>
      ${geometry}
      <material name="${id}_grey"><color rgba="0.7 0.7 0.72 1"/></material>
    </visual>
    <collision>
      ${geometry}
    </collision>${inertial}
  </link>
  <joint name="${id}_flange_joint" type="fixed">
    <parent link="${link}"/>
    <child link="${id}_flange"/>
    <origin xyz="${vec(part.mountXyz)}" rpy="${vec(part.mountRpy)}"/>
  </joint>
  <link name="${id}_flange"/>
</robot>
`;
}

export function flangeOf(part: CustomPart): string {
  return part.type === "arm" ? part.flange : `${part.id}_flange`;
}

/** The single-part model of a custom part, from "world" up. */
export function customUrdf(part: CustomPart): string {
  return part.type === "arm" ? part.urdf : meshPartUrdf(part);
}

// ---------------------------------------------------------------- arms from a URDF

export class CustomPartError extends Error {}

function parseXml(text: string): Document {
  const doc = new DOMParser().parseFromString(text, "application/xml");
  if (doc.getElementsByTagName("parsererror").length) {
    throw new CustomPartError("the URDF is not valid XML");
  }
  const robot = doc.documentElement;
  if (robot.nodeName !== "robot") throw new CustomPartError("the file has no <robot>");
  return doc;
}

const own = (robot: Element, tag: string) =>
  Array.from(robot.children).filter((e) => e.nodeName === tag);

function jointEnds(robot: Element): { parent: string; child: string }[] {
  return own(robot, "joint").map((joint) => ({
    parent: joint.getElementsByTagName("parent")[0]?.getAttribute("link") ?? "",
    child: joint.getElementsByTagName("child")[0]?.getAttribute("link") ?? "",
  }));
}

/** The links that are no joint's child. A robot has one. */
function roots(robot: Element): string[] {
  const children = new Set(jointEnds(robot).map((j) => j.child));
  return own(robot, "link")
    .map((l) => l.getAttribute("name") ?? "")
    .filter((name) => !children.has(name));
}

/** The link at the end of the longest chain, which is the flange of most arms. */
export function tipLink(robot: Element): string {
  const ends = jointEnds(robot);
  const below = new Map<string, string[]>();
  for (const { parent, child } of ends) below.set(parent, [...(below.get(parent) ?? []), child]);
  let best = { link: roots(robot)[0] ?? "", depth: -1 };
  const walk = (link: string, depth: number) => {
    if (depth > best.depth) best = { link, depth };
    for (const child of below.get(link) ?? []) walk(child, depth + 1);
  };
  walk(best.link, 0);
  return best.link;
}

export interface ArmFile {
  urdf: string;
  links: string[]; // every link, for the choice of the flange
  flange: string; // a good guess
  root: string; // the first link of the arm itself
  meshes: string[]; // the mesh paths that the URDF names, as in the files
  missing: string[]; // mesh addresses that no file fits
}

/** How many path parts, from the end, an address and a file have in common. */
function commonEnd(wanted: string[], have: string[]): number {
  let n = 0;
  while (
    n < have.length &&
    n < wanted.length &&
    have[have.length - 1 - n] === wanted[wanted.length - 1 - n]
  ) {
    n += 1;
  }
  return n;
}

const addressParts = (address: string) =>
  address.replace(/^package:\/\/|^file:\/\//, "").split("/").filter(Boolean);

/**
 * The file that a mesh address means: the one whose path is the longest end of it. Only the
 * folder the user picked, or the name of the package, may differ: visual/tip.dae is not the
 * file of collision/tip.dae. Two files that fit equally well are no answer either.
 */
export function matchFile(address: string, paths: string[]): string | undefined {
  const wanted = addressParts(address);
  const ofPackage = address.startsWith("package://");
  let best: { path: string; length: number } | undefined;
  let tie = false;
  for (const path of paths) {
    const have = path.split("/");
    const n = commonEnd(wanted, have);
    const fits = n > 0 && (n >= have.length - 1 || (ofPackage && n >= wanted.length - 1));
    if (!fits || (best && n < best.length)) continue;
    tie = !!best && n === best.length && best.path !== path;
    if (!best || n > best.length) best = { path, length: n };
  }
  return tie ? undefined : best?.path;
}

/**
 * Reads an arm. Every mesh goes to package://rdsa_custom/<id>/<path of its file>, and the arm
 * stands on the link "world", which it gets if it has none.
 */
export function readArm(text: string, id: string, paths: string[]): ArmFile {
  if (/xmlns:xacro|<xacro:/.test(text)) {
    throw new CustomPartError(
      "this is a xacro file. Run `xacro robot.urdf.xacro > robot.urdf` and upload the result",
    );
  }
  const doc = parseXml(text);
  const robot = doc.documentElement;
  if (own(robot, "joint").every((j) => ["fixed", null].includes(j.getAttribute("type")))) {
    throw new CustomPartError("the URDF has no joint that moves, so it is not an arm");
  }
  const tops = roots(robot);
  if (tops.length !== 1) {
    throw new CustomPartError(
      `the links form ${tops.length} trees, not one: they start at ${tops.join(", ")}`,
    );
  }
  const meshes: string[] = [];
  const missing: string[] = [];
  const elements = Array.from(robot.getElementsByTagName("mesh"));
  const found = elements.map((mesh) => matchFile(mesh.getAttribute("filename") ?? "", paths));
  // One file for two addresses in other folders, such as visual/tip.dae and collision/tip.dae
  // when only one tip.dae was picked: which one it is cannot be known, so it is for neither.
  const folders = new Map<string, Set<string>>();
  elements.forEach((mesh, i) => {
    const file = found[i];
    if (!file) return;
    const folder = addressParts(mesh.getAttribute("filename") ?? "").slice(0, -1).join("/");
    folders.set(file, (folders.get(file) ?? new Set()).add(folder));
  });
  elements.forEach((mesh, i) => {
    const address = mesh.getAttribute("filename") ?? "";
    const file = found[i];
    if (!file || folders.get(file)!.size > 1) {
      if (!missing.includes(address)) missing.push(address);
      return;
    }
    meshes.push(file);
    mesh.setAttribute("filename", `package://${CUSTOM_PACKAGE}/${id}/${file}`);
  });
  // Colors only, no pictures: the textures are not among the files.
  for (const texture of Array.from(robot.getElementsByTagName("texture"))) texture.remove();
  if (tops[0] !== "world") {
    const world = doc.createElement("link");
    world.setAttribute("name", "world");
    const joint = doc.createElement("joint");
    joint.setAttribute("name", `${id}_mount`);
    joint.setAttribute("type", "fixed");
    joint.innerHTML = `<parent link="world"/><child link="${escapeXml(tops[0])}"/><origin xyz="0 0 0" rpy="0 0 0"/>`;
    robot.insertBefore(joint, robot.firstElementChild);
    robot.insertBefore(world, joint);
  }
  const urdf = new XMLSerializer().serializeToString(doc);
  // As the server checks a catalog part: two parents of a link or a loop are no arm.
  const problems = treeProblems(urdf);
  if (problems.length) throw new CustomPartError(`the links are not one tree: ${problems.join("; ")}`);
  const links = own(robot, "link")
    .map((l) => l.getAttribute("name") ?? "")
    .filter((name) => name !== "world");
  return {
    urdf,
    links,
    flange: tipLink(robot),
    root: tops[0],
    meshes: [...new Set(meshes)],
    missing,
  };
}

// ---------------------------------------------------------------- joining

/** A part from "world" up, and the link that the next one goes on. */
export interface Piece {
  id: string;
  urdf: string;
  flange: string;
  flangeRpy?: string; // turns the next part, as flange_rpy in the catalog
  yaw?: number; // radians: turns this part about the z axis of the flange it is on
  offset?: readonly number[]; // x, y, z in mm, roll and pitch in degrees, off that flange (#218)
}

/** Frames to show in the 3D view: where each part is mounted, and where the next one goes. */
export interface Frame {
  link: string;
  kind: "flange" | "mount";
}

/**
 * Puts each piece on the flange of the one below, as rdsa/rdsa/assembly does: the joints that
 * hang from "world" hang from that flange instead.
 */
export function joinPieces(pieces: Piece[], name: string): string {
  return joinWithFrames(pieces, name).urdf;
}

export function joinWithFrames(pieces: Piece[], name: string): { urdf: string; frames: Frame[] } {
  const frames: Frame[] = [];
  if (!pieces.length) throw new CustomPartError("no parts");
  const out = document.implementation.createDocument(null, "robot", null);
  const robot = out.documentElement;
  robot.setAttribute("name", name);
  const seen = { link: new Set<string>(), joint: new Set<string>() };
  const colours = new Map<string, string>(); // material name -> what it is
  const add = (element: Element) => {
    const tag = element.nodeName;
    const key = element.getAttribute("name") ?? "";
    if (tag === "material") {
      if (colours.has(key)) return; // the same color twice: renamed before, if it differs
      colours.set(key, element.innerHTML.trim());
    } else if (tag === "link" || tag === "joint") {
      if (seen[tag].has(key)) throw new CustomPartError(`two parts have a ${tag} named "${key}"`);
      seen[tag].add(key);
    }
    robot.appendChild(out.importNode(element, true));
  };
  /** A material of this part with the name of another colour gets a name of its own (#178). */
  const ownColours = (part: Element, id: string) => {
    for (const material of Array.from(part.children).filter((e) => e.nodeName === "material")) {
      const name = material.getAttribute("name") ?? "";
      const known = colours.get(name);
      if (known === undefined || known === material.innerHTML.trim()) continue;
      let renamed = `${id}_${name}`;
      for (let n = 2; colours.has(renamed); n++) renamed = `${id}_${name}_${n}`;
      material.setAttribute("name", renamed);
      for (const use of Array.from(part.getElementsByTagName("material"))) {
        if (use !== material && use.getAttribute("name") === name) use.setAttribute("name", renamed);
      }
    }
  };
  const world = out.createElement("link");
  world.setAttribute("name", "world");
  add(world);

  const fixed = (child: string, from: string, rpy: string, xyz = "0 0 0") => {
    const link = out.createElement("link");
    link.setAttribute("name", child);
    add(link);
    // Elements, not text: a link name can hold & or < (#177).
    const joint = out.createElement("joint");
    joint.setAttribute("name", `${child}_joint`);
    joint.setAttribute("type", "fixed");
    for (const [tag, attributes] of [
      ["parent", { link: from }],
      ["child", { link: child }],
      ["origin", { xyz, rpy }],
    ] as const) {
      const element = out.createElement(tag);
      for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
      joint.appendChild(element);
    }
    add(joint);
  };

  let parent = "world";
  for (const piece of pieces) {
    const [x = 0, y = 0, z = 0, roll = 0, pitch = 0] = piece.offset ?? [];
    if (piece.yaw || [x, y, z, roll, pitch].some((v) => v !== 0)) {
      // A link of its own, so that the turn is about the flange whatever the part's own origin.
      const turned = `${piece.id}_turn`;
      const radians = (degrees: number) => num(degrees * (Math.PI / 180));
      const rpy = `${radians(roll)} ${radians(pitch)} ${num(piece.yaw ?? 0)}`;
      fixed(turned, parent, rpy, [x, y, z].map((v) => num(v / 1000)).join(" "));
      parent = turned;
    }
    const part = parseXml(piece.urdf).documentElement;
    ownColours(part, piece.id);
    for (const element of Array.from(part.children)) {
      if (element.nodeName === "link" && element.getAttribute("name") === "world") continue;
      if (element.nodeName === "joint") {
        const from = element.getElementsByTagName("parent")[0];
        if (from?.getAttribute("link") === "world") {
          from.setAttribute("link", parent);
          const child = element.getElementsByTagName("child")[0]?.getAttribute("link");
          if (child) frames.push({ link: child, kind: "mount" });
        }
      }
      add(element);
    }
    const last = piece === pieces[pieces.length - 1];
    if (!piece.flange && last) continue; // a catalog gripper has none, and needs none on top
    if (!seen.link.has(piece.flange)) {
      throw new CustomPartError(`${piece.id} has no link "${piece.flange}"`);
    }
    parent = piece.flange;
    const turn = piece.flangeRpy ?? "0 0 0";
    if (turn.trim().split(/\s+/).some((v) => Number(v) !== 0) && !last) {
      // As in rdsa/rdsa/assembly: a link of its own, not the origin of the next part.
      const turned = `${piece.id}_flange`;
      fixed(turned, parent, turn);
      parent = turned;
    }
    if (parent) frames.push({ link: parent, kind: "flange" });
  }
  const urdf = `<?xml version="1.0"?>\n${new XMLSerializer().serializeToString(out)}\n`;
  const problems = treeProblems(urdf);
  if (problems.length) throw new CustomPartError(`the parts do not form one robot: ${problems.join("; ")}`);
  return { urdf, frames };
}


// ---------------------------------------------------------------- snapping

/** A side of the box around a mesh, as the axis that points out of it. */
export type Side = "-z" | "+z" | "-x" | "+x" | "-y" | "+y";

export const SIDES: { value: Side; label: string }[] = [
  { value: "-z", label: "Bottom (−Z)" },
  { value: "+z", label: "Top (+Z)" },
  { value: "-x", label: "−X" },
  { value: "+x", label: "+X" },
  { value: "-y", label: "−Y" },
  { value: "+y", label: "+Y" },
];

/** The turn (roll, pitch, yaw) that makes this side face down, onto the flange or the floor. */
export const SIDE_DOWN: Record<Side, Vec3> = {
  "-z": [0, 0, 0],
  "+z": [Math.PI, 0, 0],
  "-x": [0, -Math.PI / 2, 0],
  "+x": [0, Math.PI / 2, 0],
  "-y": [Math.PI / 2, 0, 0],
  "+y": [-Math.PI / 2, 0, 0],
};

/**
 * The side that a part is mounted by: CAD programs put the origin of a part where it is
 * mounted, so the side nearest the origin. An origin well inside the mesh says nothing,
 * and then it is the bottom.
 */
export function mountingSide(min: Vec3, max: Vec3): Side {
  const sides: [Side, number][] = [
    ["-x", -min[0]],
    ["+x", max[0]],
    ["-y", -min[1]],
    ["+y", max[1]],
    ["-z", -min[2]],
    ["+z", max[2]],
  ];
  const size = Math.max(...max.map((v, i) => v - min[i]));
  const [side, distance] = sides.reduce((a, b) => (Math.abs(b[1]) < Math.abs(a[1]) ? b : a));
  return Math.abs(distance) <= 0.1 * size ? side : "-z";
}

export interface LinkMesh {
  file: string; // as the URDF names it
  xyz: Vec3;
  rpy: Vec3;
  scale: Vec3;
}

const triple = (text: string | null, fallback: number): Vec3 => {
  const v = (text ?? "").trim().split(/\s+/).filter(Boolean).map(Number);
  return v.length === 3 && v.every(Number.isFinite) ? (v as Vec3) : [fallback, fallback, fallback];
};

/** The visual meshes of a link, in its frame. */
export function linkMeshes(urdf: string, link: string): LinkMesh[] {
  const robot = parseXml(urdf).documentElement;
  const element = own(robot, "link").find((l) => l.getAttribute("name") === link);
  return own(element ?? robot, "visual").flatMap((visual) => {
    const mesh = visual.getElementsByTagName("mesh")[0];
    if (!mesh) return [];
    const origin = own(visual, "origin")[0];
    return [
      {
        file: mesh.getAttribute("filename") ?? "",
        xyz: triple(origin?.getAttribute("xyz") ?? null, 0),
        rpy: triple(origin?.getAttribute("rpy") ?? null, 0),
        scale: triple(mesh.getAttribute("scale"), 1),
      },
    ];
  });
}

/** The axis of the joint that moves the link, in the frame of the link, or z. */
export function jointAxis(urdf: string, link: string): Vec3 {
  const robot = parseXml(urdf).documentElement;
  const joint = own(robot, "joint").find(
    (j) => j.getElementsByTagName("child")[0]?.getAttribute("link") === link,
  );
  if (!joint || joint.getAttribute("type") === "fixed") return [0, 0, 1];
  const axis = triple(own(joint, "axis")[0]?.getAttribute("xyz") ?? null, NaN);
  const length = Math.hypot(...axis);
  return length > 0 ? (axis.map((v) => v / length) as Vec3) : [1, 0, 0]; // URDF: x if not given
}

/** The joint that carries the arm, from "world". */
export const mountJoint = (id: string) => `${id}_mount`;

/** A frame on the end of a link, where the gripper goes, as a link of its own. */
export function addFrame(urdf: string, parent: string, name: string, xyz: Vec3, rpy: Vec3): string {
  const doc = parseXml(urdf);
  const robot = doc.documentElement;
  const link = doc.createElement("link");
  link.setAttribute("name", name);
  const joint = parseXml(
    `<robot><joint name="${escapeXml(name)}_joint" type="fixed"><parent link="${escapeXml(parent)}"/><child link="${escapeXml(name)}"/><origin xyz="${vec(xyz)}" rpy="${vec(rpy)}"/></joint></robot>`,
  ).documentElement.firstElementChild!;
  robot.appendChild(doc.importNode(joint, true));
  robot.appendChild(link);
  return new XMLSerializer().serializeToString(doc);
}

/** Moves the arm up or down on what it stands on, so that its lowest point sits there. */
export function liftArm(urdf: string, id: string, z: number): string {
  const doc = parseXml(urdf);
  const joint = own(doc.documentElement, "joint").find(
    (j) => j.getAttribute("name") === mountJoint(id),
  );
  const origin = joint && own(joint, "origin")[0];
  if (!origin) return urdf;
  const [x, y] = triple(origin.getAttribute("xyz"), 0);
  origin.setAttribute("xyz", vec([x, y, z]));
  return new XMLSerializer().serializeToString(doc);
}
