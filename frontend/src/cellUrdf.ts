/**
 * One URDF of a whole workcell (#263), as rdsa.scene.cell_urdf writes it: a link per entity frame
 * under one world link, and each robot's own URDF with every name prefixed. sceneCases.json keeps
 * the link names and poses the same as Python's.
 */
import {
  localFrames,
  order,
  parentName,
  rpyOf,
  rpyOfMatrix,
  shapeHeight,
  tfName,
  WORLD,
  type Diagnostic,
  type Fixture,
  type Mesh,
  type Scene,
  type Transform,
} from "./scene";

const PER_ROBOT = ["transmission", "ros2_control", "gazebo"];

export interface Cell {
  urdf: string;
  names: Record<string, { links: Record<string, string>; joints: Record<string, string> }>;
  diagnostics: Diagnostic[];
  omitted: string[];
}

/** As Python's repr of a float, enough for a URDF: shortest round trip, never -0. */
const num = (v: number) => String(Number(v.toPrecision(15)) + 0);
const triple = (v: number[]) => v.map(num).join(" ");

/** Where a fixture's mesh is, for the browser. The file stays in this browser. */
export const sceneMeshKey = (mesh: Mesh) => `scene/${mesh.sha256}/${mesh.file}`;

export function cellUrdf(
  scene: Scene,
  robots: Record<string, string>,
  meshUri: (mesh: Mesh) => string = (mesh) =>
    `package://rdsa_cell/meshes/${mesh.sha256.slice(0, 12)}/${mesh.file}`,
): Cell {
  const doc = document.implementation.createDocument(null, "robot", null);
  const root = doc.documentElement;
  root.setAttribute("name", scene.id);
  const add = (parent: Element, tag: string, attrs: Record<string, string> = {}) => {
    const element = doc.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) element.setAttribute(k, v);
    parent.appendChild(element);
    return element;
  };
  const origin = (parent: Element, xyz: number[], rpy: number[]) =>
    add(parent, "origin", { xyz: triple(xyz), rpy: triple(rpy) });
  const fixed = (name: string, parent: string, child: string, t: Transform | null) => {
    const joint = add(root, "joint", { name, type: "fixed" });
    add(joint, "parent", { link: parent });
    add(joint, "child", { link: child });
    if (t) origin(joint, t.translation_m, rpyOf(t));
    else origin(joint, [0, 0, 0], [0, 0, 0]);
  };
  const cell: Cell = { urdf: "", names: {}, diagnostics: [], omitted: [] };
  const used = new Map<string, string>([[WORLD, WORLD]]);
  const claim = (name: string, owner: string) => {
    if (used.has(name) && used.get(name) !== owner) {
      cell.diagnostics.push({
        code: "SCENE_NAME_COLLISION",
        severity: "error",
        entity: owner,
        observed: name,
        message: `${owner} and ${used.get(name)} both make the TF frame ${name}`,
        next_action: "Change an id or a prefix so that every name is its own.",
      });
    }
    if (!used.has(name)) used.set(name, owner);
  };
  add(root, "link", { name: WORLD });

  const geometry = (link: Element, fixture: Fixture) => {
    for (const role of ["visual", "collision"]) {
      const element = add(link, role);
      if (fixture.shape) {
        origin(element, [0, 0, shapeHeight(fixture.shape) / 2], [0, 0, 0]);
        const g = add(element, "geometry");
        if (fixture.shape.type === "box") add(g, "box", { size: triple(fixture.shape.size_m) });
        else add(g, "cylinder", { radius: num(fixture.shape.radius_m), length: num(fixture.shape.height_m) });
      } else if (fixture.mesh) {
        origin(element, [0, 0, 0], [0, 0, 0]);
        const g = add(element, "geometry");
        const s = num(fixture.mesh.scale_to_m);
        add(g, "mesh", { filename: meshUri(fixture.mesh), scale: `${s} ${s} ${s}` });
      }
      if (role === "visual") {
        const material = add(element, "material", { name: `rdsa_${fixture.role}` });
        add(material, "color", { rgba: FIXTURE_COLORS[fixture.role] ?? "0.6 0.6 0.6 1" });
      }
    }
  };

  for (const entity of order(scene)) {
    claim(entity.id, entity.id);
    const link = add(root, "link", { name: entity.id });
    if (entity.kind === "fixture") {
      geometry(link, entity);
      if (entity.shape) {
        cell.omitted.push(`${entity.id}: the ${entity.role} is a ${entity.shape.type} envelope, not its real shape`);
      }
      if (entity.role === "conveyor") cell.omitted.push(`${entity.id}: no belt motion`);
    }
    if (entity.kind === "sensor") {
      cell.omitted.push(`${entity.id}: a ${entity.sensor} frame only, no sensor data`);
    }
    fixed(`${entity.id}_joint`, parentName(entity), entity.id, entity.transform);
    for (const [name, [rotation, xyz]] of localFrames(entity)) {
      const child = tfName(entity.id, name);
      claim(child, entity.id);
      add(root, "link", { name: child });
      const joint = add(root, "joint", { name: `${child}_joint`, type: "fixed" });
      add(joint, "parent", { link: entity.id });
      add(joint, "child", { link: child });
      origin(joint, xyz, rpyOfMatrix(rotation));
    }
    if (entity.kind !== "robot") continue;
    const urdf = robots[entity.id];
    if (urdf === undefined) {
      cell.diagnostics.push({
        code: "SCENE_ROBOT_UNRESOLVED",
        severity: "warning",
        entity: entity.id,
        message: `${entity.id}'s assembly was not resolved: it is a frame only`,
        next_action: "Resolve its assembly, then compose the scene again.",
      });
      continue;
    }
    let robot: Element;
    try {
      robot = new DOMParser().parseFromString(urdf, "application/xml").documentElement;
      if (robot.nodeName !== "robot") throw new Error("not a URDF");
    } catch (error) {
      cell.diagnostics.push({
        code: "SCENE_ROBOT_INVALID",
        severity: "error",
        entity: entity.id,
        message: String(error instanceof Error ? error.message : error),
      });
      continue;
    }
    const p = entity.prefix;
    const top = [...robot.children];
    const named = (tag: string) => top.filter((e) => e.nodeName === tag);
    const links = Object.fromEntries(named("link").map((l) => [l.getAttribute("name")!, p + l.getAttribute("name")]));
    const joints = Object.fromEntries(named("joint").map((j) => [j.getAttribute("name")!, p + j.getAttribute("name")]));
    const leftOut = [...new Set(top.filter((e) => PER_ROBOT.includes(e.nodeName)).map((e) => e.nodeName))].sort();
    for (const element of top) {
      if (PER_ROBOT.includes(element.nodeName)) continue;
      const copy = doc.importNode(element, true) as Element;
      if (copy.nodeName === "link" || copy.nodeName === "joint" || copy.nodeName === "material") {
        const name = copy.getAttribute("name");
        if (name) copy.setAttribute("name", p + name);
      }
      for (const material of copy.querySelectorAll("material")) {
        const name = material.getAttribute("name");
        if (name) material.setAttribute("name", p + name);
      }
      if (copy.nodeName === "joint") {
        for (const end of copy.querySelectorAll(":scope > parent, :scope > child")) {
          const name = end.getAttribute("link");
          if (name && name in links) end.setAttribute("link", links[name]);
        }
        const mimic = copy.querySelector(":scope > mimic");
        const source = mimic?.getAttribute("joint");
        if (mimic && source && source in joints) mimic.setAttribute("joint", joints[source]);
      }
      root.appendChild(copy);
    }
    const children = new Set(
      named("joint").map((j) => j.querySelector(":scope > child")?.getAttribute("link")),
    );
    const roots = Object.keys(links).filter((name) => !children.has(name));
    if (roots.length !== 1) {
      cell.diagnostics.push({
        code: "SCENE_ROBOT_INVALID",
        severity: "error",
        entity: entity.id,
        message: `the robot has ${roots.length} root links`,
      });
      continue;
    }
    cell.names[entity.id] = { links, joints };
    for (const name of [...Object.values(links), ...Object.values(joints)]) claim(name, entity.id);
    const mount = `${entity.id}_mount_joint`;
    claim(mount, entity.id);
    fixed(mount, entity.id, links[roots[0]], null);
    if (leftOut.length) {
      cell.omitted.push(`${entity.id}: its ${leftOut.join(", ")} elements stay in its own package`);
    }
  }
  cell.urdf = `<?xml version="1.0"?>\n${new XMLSerializer().serializeToString(root)}\n`;
  return cell;
}

/** Plain colours by role, so that a conveyor and a fence are told apart at a glance. */
const FIXTURE_COLORS: Record<string, string> = {
  conveyor: "0.25 0.27 0.3 1",
  pallet: "0.72 0.55 0.33 1",
  table: "0.62 0.64 0.67 1",
  fence: "0.95 0.75 0.1 0.5",
  pedestal: "0.4 0.42 0.45 1",
  other: "0.55 0.6 0.65 1",
};
