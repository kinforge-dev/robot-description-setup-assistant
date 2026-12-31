/**
 * Scenes in the browser (#263): the same as rdsa/rdsa/contracts/scene.py and rdsa/rdsa/scene,
 * for the website, which has no server. __tests__/sceneCases.json, written by
 * rdsa/test/test_scene.py, keeps the two the same.
 *
 * A scene places entities (station groups, robots, fixtures, sensors, task targets) in one
 * world. Each has a parent (an entity and one of its frames, or world) and a transform in it:
 * metres, and roll, pitch, yaw in radians about the fixed X, Y, Z axes, as URDF.
 */
import {
  quaternion as quaternionOfRpy,
  rpy as rpyOfQuaternion,
  validateSpec,
  type Diagnostic,
  type Transform,
} from "./assemblySpec";

export type { Diagnostic, Transform };

export const SCHEMA = "rdsa.scene";
export const VERSION = "1.0";
export const WORLD = "world";
export const ORIGIN = "origin";
export const TOP = "top";
const ID = /^[a-z][a-z0-9_]*$/;
const PREFIX = /^([a-z][a-z0-9_]*_)?$/;
const NAMESPACE = /^[a-z][a-z0-9_]*(\/[a-z][a-z0-9_]*)*$/;

export type Role = "conveyor" | "pallet" | "table" | "fence" | "pedestal" | "other";
export const ROLES: Role[] = ["conveyor", "pallet", "table", "fence", "pedestal", "other"];
export type Extrinsics = "measured" | "calibrated" | "cad" | "user_supplied" | "unknown";
export const EXTRINSICS: Extrinsics[] = ["measured", "calibrated", "cad", "user_supplied", "unknown"];

export interface Parent {
  entity: string;
  frame: string;
}
export type Shape =
  | { type: "box"; size_m: [number, number, number] }
  | { type: "cylinder"; radius_m: number; height_m: number };
export interface Mesh {
  file: string;
  sha256: string;
  scale_to_m: number;
}

interface Base {
  id: string;
  parent: Parent | null;
  transform: Transform;
  label?: string;
}
export interface Group extends Base {
  kind: "group";
}
export interface Robot extends Base {
  kind: "robot";
  assembly: Record<string, unknown>;
  prefix: string;
  namespace: string;
  joints?: Record<string, number>;
}
export interface Fixture extends Base {
  kind: "fixture";
  role: Role;
  shape?: Shape;
  mesh?: Mesh;
  locked?: boolean;
  frames?: Record<string, Transform>;
}
export interface Sensor extends Base {
  kind: "sensor";
  sensor: string;
  extrinsics: Extrinsics;
}
export interface Target extends Base {
  kind: "target";
}
export type Entity = Group | Robot | Fixture | Sensor | Target;
export type Kind = Entity["kind"];

export interface Scene {
  schema: "rdsa.scene";
  version: string;
  id: string;
  units: { length: string; angle: string };
  entities: Entity[];
}

// Poses ------------------------------------------------------------------------------------

export type Matrix = [number[], number[], number[]]; // rows
export type Pose = [Matrix, [number, number, number]];
export const IDENTITY: Matrix = [
  [1, 0, 0],
  [0, 1, 0],
  [0, 0, 1],
];

/** As rdsa.export.kinematics.rpy_matrix: R = Rz(yaw) Ry(pitch) Rx(roll). */
export function rpyMatrix(roll: number, pitch: number, yaw: number): Matrix {
  const [cr, sr, cp, sp] = [Math.cos(roll), Math.sin(roll), Math.cos(pitch), Math.sin(pitch)];
  const [cy, sy] = [Math.cos(yaw), Math.sin(yaw)];
  return [
    [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
    [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
    [-sp, cp * sr, cp * cr],
  ];
}

const mul = (a: Matrix, b: Matrix): Matrix =>
  [0, 1, 2].map((i) =>
    [0, 1, 2].map((j) => a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j]),
  ) as Matrix;
const apply = (m: Matrix, v: number[]): [number, number, number] =>
  [0, 1, 2].map((i) => m[i][0] * v[0] + m[i][1] * v[1] + m[i][2] * v[2]) as [
    number,
    number,
    number,
  ];

export function compose(a: Pose, b: Pose): Pose {
  const moved = apply(a[0], b[1]);
  return [mul(a[0], b[0]), [a[1][0] + moved[0], a[1][1] + moved[1], a[1][2] + moved[2]]];
}

export function rpyOf(t: Transform): [number, number, number] {
  return t.rpy_rad ?? rpyOfQuaternion(t.quaternion_xyzw!);
}

export function poseOf(t: Transform): Pose {
  return [rpyMatrix(...rpyOf(t)), [...t.translation_m] as [number, number, number]];
}

/** As rdsa.export.kinematics.quaternion: x, y, z, w with w >= 0. */
export function quaternionOf(m: Matrix): [number, number, number, number] {
  const trace = m[0][0] + m[1][1] + m[2][2];
  let q: [number, number, number, number];
  if (trace > 0) {
    const s = 2 * Math.sqrt(trace + 1);
    q = [(m[2][1] - m[1][2]) / s, (m[0][2] - m[2][0]) / s, (m[1][0] - m[0][1]) / s, s / 4];
  } else if (m[0][0] > m[1][1] && m[0][0] > m[2][2]) {
    const s = 2 * Math.sqrt(1 + m[0][0] - m[1][1] - m[2][2]);
    q = [s / 4, (m[0][1] + m[1][0]) / s, (m[0][2] + m[2][0]) / s, (m[2][1] - m[1][2]) / s];
  } else if (m[1][1] > m[2][2]) {
    const s = 2 * Math.sqrt(1 + m[1][1] - m[0][0] - m[2][2]);
    q = [(m[0][1] + m[1][0]) / s, s / 4, (m[1][2] + m[2][1]) / s, (m[0][2] - m[2][0]) / s];
  } else {
    const s = 2 * Math.sqrt(1 + m[2][2] - m[0][0] - m[1][1]);
    q = [(m[0][2] + m[2][0]) / s, (m[1][2] + m[2][1]) / s, s / 4, (m[1][0] - m[0][1]) / s];
  }
  return q[3] >= 0 ? q : (q.map((v) => -v) as typeof q);
}

export const rpyOfMatrix = (m: Matrix) => rpyOfQuaternion(quaternionOf(m));
export { quaternionOfRpy };

/** The TF frame of an entity's frame: its id for origin, id_frame for the others. */
export function tfName(entity: string, frame: string): string {
  if (entity === WORLD) return WORLD;
  return frame === ORIGIN ? entity : `${entity}_${frame}`;
}

export function shapeHeight(shape: Shape): number {
  return shape.type === "box" ? shape.size_m[2] : shape.height_m;
}

/** An entity's frames other than origin, from its origin. */
export function localFrames(entity: Entity): [string, Pose][] {
  if (entity.kind !== "fixture") return [];
  const found: [string, Pose][] = [];
  if (entity.shape) found.push([TOP, [IDENTITY, [0, 0, shapeHeight(entity.shape)]]]);
  for (const name of Object.keys(entity.frames ?? {}).sort()) {
    found.push([name, poseOf(entity.frames![name])]);
  }
  return found;
}

/** The frames a child can be attached to. */
export function framesOf(entity: Entity): string[] {
  return [ORIGIN, ...localFrames(entity).map(([name]) => name)];
}

export const parentName = (entity: Entity) =>
  entity.parent ? tfName(entity.parent.entity, entity.parent.frame) : WORLD;

/** Parents before children; the file's order otherwise. The scene is valid. */
export function order(scene: Scene): Entity[] {
  const placed = new Set([WORLD]);
  let left = [...scene.entities];
  const out: Entity[] = [];
  while (left.length) {
    const ready = left.filter((e) => !e.parent || placed.has(e.parent.entity));
    if (!ready.length) throw new Error("the scene's parents form a loop");
    for (const entity of ready) {
      out.push(entity);
      placed.add(entity.id);
    }
    left = left.filter((e) => !ready.includes(e));
  }
  return out;
}

/** Every TF frame of the entities in world, composed once from the root down. */
export function worldPoses(scene: Scene): Map<string, Pose> {
  const poses = new Map<string, Pose>([[WORLD, [IDENTITY, [0, 0, 0]]]]);
  for (const entity of order(scene)) {
    const origin = compose(poses.get(parentName(entity))!, poseOf(entity.transform));
    poses.set(entity.id, origin);
    for (const [name, local] of localFrames(entity)) {
      poses.set(tfName(entity.id, name), compose(origin, local));
    }
  }
  return poses;
}

export interface FrameRecord {
  name: string;
  entity: string;
  kind: Kind;
  frame: string;
  parent: string;
  source: "scene" | "derived";
  xyz: [number, number, number];
  quaternion_xyzw: [number, number, number, number];
}

export function inventory(scene: Scene): FrameRecord[] {
  const poses = worldPoses(scene);
  const out: FrameRecord[] = [];
  for (const entity of order(scene)) {
    const frames: [string, string, "scene" | "derived"][] = [
      [ORIGIN, parentName(entity), "scene"],
      ...localFrames(entity).map(
        ([name]) => [name, entity.id, name === TOP ? "derived" : "scene"] as [
          string,
          string,
          "scene" | "derived",
        ],
      ),
    ];
    for (const [frame, parent, source] of frames) {
      const name = tfName(entity.id, frame);
      const [rotation, xyz] = poses.get(name)!;
      out.push({
        name,
        entity: entity.id,
        kind: entity.kind,
        frame,
        parent,
        source,
        xyz,
        quaternion_xyzw: quaternionOf(rotation),
      });
    }
  }
  return out;
}

// Validation -------------------------------------------------------------------------------

const finite = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const diag = (code: string, message: string, extra: Partial<Diagnostic> = {}): Diagnostic => ({
  code,
  severity: "error",
  message,
  ...extra,
});

function transformProblems(t: unknown, path: string, entity: string): Diagnostic[] {
  const record = (t ?? {}) as Partial<Transform>;
  const numbers = [
    ...(Array.isArray(record.translation_m) ? record.translation_m : [NaN]),
    ...(record.rpy_rad ?? []),
    ...(record.quaternion_xyzw ?? []),
  ];
  if (
    !Array.isArray(record.translation_m) ||
    record.translation_m.length !== 3 ||
    (!record.rpy_rad && !record.quaternion_xyzw)
  ) {
    return [
      diag("SCENE_MISSING_FIELD", "a transform has translation_m and a rotation", {
        path,
        entity,
        next_action: "Write the value out: nothing is assumed.",
      }),
    ];
  }
  if (!numbers.every(finite)) {
    return [
      diag("SCENE_NOT_FINITE", "every number of a transform is finite", {
        path,
        entity,
        next_action: "Give a finite number.",
      }),
    ];
  }
  return [];
}

/** The problems of a scene; errors refuse it. ``available`` holds the sha256 of the meshes this
 * browser has: a fixture whose mesh is not among them is missing. */
export function validateScene(data: unknown, available?: Set<string>): Diagnostic[] {
  const scene = (data ?? {}) as Partial<Scene>;
  const version = typeof scene.version === "string" ? scene.version : "";
  if (version && /^\d+\./.test(version) && !version.startsWith("1.")) {
    return [
      diag("SCENE_UNSUPPORTED_VERSION", "this reader takes version 1.x of a scene", {
        path: "version",
        observed: version,
      }),
    ];
  }
  const found: Diagnostic[] = [];
  if (scene.schema !== SCHEMA) found.push(diag("SCENE_INVALID_FIELD", `schema is ${SCHEMA}`, { path: "schema" }));
  if (typeof scene.id !== "string" || !ID.test(scene.id)) {
    found.push(diag("SCENE_INVALID_FIELD", "a scene has an id of lower case letters, digits and _", { path: "id" }));
  }
  const units = (scene.units ?? {}) as Scene["units"];
  for (const [key, allowed] of [
    ["length", "m"],
    ["angle", "rad"],
  ] as const) {
    if (units[key] !== allowed) {
      found.push(
        diag("SCENE_INVALID_UNIT", `a scene keeps every ${key} in ${allowed}, not ${units[key]}`, {
          path: `units.${key}`,
          expected: [allowed],
          observed: units[key],
          next_action: `Convert the values to ${allowed} and write ${allowed}.`,
        }),
      );
    }
  }
  const entities = Array.isArray(scene.entities) ? scene.entities : [];
  const index = new Map<string, number>();
  entities.forEach((entity, i) => {
    const at = `entities[${i}]`;
    if (typeof entity?.id !== "string" || !ID.test(entity.id)) {
      found.push(diag("SCENE_INVALID_FIELD", "an id is lower case letters, digits and _", { path: `${at}.id` }));
    } else if (entity.id === WORLD) {
      found.push(diag("SCENE_RESERVED_ID", "world is the scene's root frame", { path: `${at}.id`, entity: entity.id }));
    } else if (index.has(entity.id)) {
      found.push(
        diag("SCENE_DUPLICATE_ID", `entities[${index.get(entity.id)}] already has the id ${entity.id}`, {
          path: `${at}.id`,
          entity: entity.id,
          next_action: "Give each entity its own id.",
        }),
      );
    } else {
      index.set(entity.id, i);
    }
    found.push(...transformProblems(entity?.transform, `${at}.transform`, entity?.id));
  });
  if (found.some((d) => ["SCENE_DUPLICATE_ID", "SCENE_RESERVED_ID", "SCENE_INVALID_FIELD"].includes(d.code))) {
    return found;
  }
  entities.forEach((entity, i) => {
    const at = `entities[${i}]`;
    if (entity.kind === "fixture") {
      if (!entity.shape === !entity.mesh) {
        found.push(
          diag("SCENE_FIXTURE_GEOMETRY", `${entity.id} needs exactly one of shape and mesh`, {
            path: at,
            entity: entity.id,
            next_action: "Give a parametric envelope or the file of its mesh.",
          }),
        );
      }
      const sizes = entity.shape
        ? entity.shape.type === "box"
          ? entity.shape.size_m
          : [entity.shape.radius_m, entity.shape.height_m]
        : entity.mesh
          ? [entity.mesh.scale_to_m]
          : [];
      if (!sizes.every((v) => finite(v) && v > 0)) {
        found.push(
          diag("SCENE_INVALID_FIELD", `the sizes of ${entity.id} are positive metres`, {
            path: `${at}.${entity.shape ? "shape" : "mesh"}`,
            entity: entity.id,
            next_action: "Correct the value.",
          }),
        );
      }
      if (entity.mesh && available && !available.has(entity.mesh.sha256)) {
        found.push(
          diag(
            "SCENE_FIXTURE_MISSING",
            `the mesh of ${entity.id} is not on this computer: it was kept private where the scene was made`,
            {
              path: `${at}.mesh`,
              entity: entity.id,
              observed: entity.mesh.sha256,
              next_action: `Add the file ${entity.mesh.file} again, or replace the fixture.`,
            },
          ),
        );
      }
      for (const name of Object.keys(entity.frames ?? {}).sort()) {
        if (name === ORIGIN || name === TOP || !ID.test(name)) {
          found.push(
            diag("SCENE_INVALID_FRAME", `${name} is not a frame name a fixture can declare`, {
              path: `${at}.frames.${name}`,
              entity: entity.id,
              observed: name,
            }),
          );
        }
        found.push(...transformProblems(entity.frames![name], `${at}.frames.${name}`, entity.id));
      }
    }
    if (entity.kind === "sensor" && entity.extrinsics === "unknown") {
      found.push(
        diag("SCENE_EXTRINSICS_UNKNOWN", `where ${entity.id} is was not measured or given: its frame is a placeholder`, {
          severity: "warning",
          path: `${at}.extrinsics`,
          entity: entity.id,
          next_action: "Give its calibrated or measured pose.",
        }),
      );
    }
    if (entity.kind === "robot") {
      if (!PREFIX.test(entity.prefix ?? "-")) {
        found.push(diag("SCENE_INVALID_FIELD", "a prefix is empty or ends with _, such as left_", { path: `${at}.prefix`, entity: entity.id }));
      }
      if (!NAMESPACE.test(entity.namespace ?? "")) {
        found.push(diag("SCENE_INVALID_FIELD", "a namespace is words of lower case letters, digits and _ between /", { path: `${at}.namespace`, entity: entity.id }));
      }
      for (const problem of validateSpec(entity.assembly)) {
        found.push({ ...problem, path: `${at}.assembly.${problem.path ?? ""}`, entity: entity.id });
      }
    }
    const parent = entity.parent;
    if (!parent || parent.entity === WORLD) {
      if (parent && parent.frame !== ORIGIN) found.push(missingFrame(at, WORLD, parent.frame, [ORIGIN]));
      return;
    }
    if (!index.has(parent.entity)) {
      found.push(
        diag("SCENE_UNKNOWN_PARENT", `no entity has the id ${parent.entity}`, {
          path: `${at}.parent.entity`,
          entity: entity.id,
          observed: parent.entity,
          next_action: "Name an entity of this scene, or world.",
        }),
      );
      return;
    }
    const above = entities[index.get(parent.entity)!];
    if (above.kind === "robot" && parent.frame !== ORIGIN) {
      found.push(
        diag(
          "SCENE_MOVING_PARENT",
          `${entity.id} is attached to a moving frame of ${above.id}; version 1 of a scene attaches only to fixed frames`,
          {
            path: `${at}.parent.frame`,
            entity: entity.id,
            observed: parent.frame,
            next_action: `Put it in ${above.id}'s assembly, or attach it to origin.`,
          },
        ),
      );
    } else if (!framesOf(above).includes(parent.frame)) {
      found.push(missingFrame(at, above.id, parent.frame, framesOf(above)));
    }
  });
  found.push(...cycles(entities, index), ...instances(entities));
  return found;
}

function missingFrame(at: string, parent: string, frame: string, frames: string[]): Diagnostic {
  return diag("SCENE_MISSING_FRAME", `${parent} has no frame ${frame}`, {
    path: `${at}.parent.frame`,
    entity: parent,
    expected: frames,
    observed: frame,
    next_action: `Attach to one of ${frames.join(", ")}.`,
  });
}

function cycles(entities: Entity[], index: Map<string, number>): Diagnostic[] {
  const found: Diagnostic[] = [];
  const reported = new Set<string>();
  for (const entity of entities) {
    const seen: string[] = [];
    let here: Entity | undefined = entity;
    while (here?.parent && !seen.includes(here.id)) {
      seen.push(here.id);
      const parentId: string = here.parent.entity;
      here = index.has(parentId) ? entities[index.get(parentId)!] : undefined;
    }
    if (here && seen.includes(here.id) && !reported.has(here.id)) {
      const loop = seen.slice(seen.indexOf(here.id));
      loop.forEach((id) => reported.add(id));
      found.push(
        diag("SCENE_CYCLE", `the parents form a loop: ${[...loop, here.id].join(" -> ")}`, {
          path: `entities[${index.get(here.id)}].parent`,
          entity: here.id,
          observed: [...loop, here.id],
          next_action: "Give one entity of the loop another parent, or world.",
        }),
      );
    }
  }
  return found;
}

function instances(entities: Entity[]): Diagnostic[] {
  const found: Diagnostic[] = [];
  const robots = entities
    .map((e, i) => [i, e] as const)
    .filter((pair): pair is readonly [number, Robot] => pair[1].kind === "robot");
  for (const [key, code] of [
    ["prefix", "SCENE_DUPLICATE_PREFIX"],
    ["namespace", "SCENE_DUPLICATE_NAMESPACE"],
  ] as const) {
    const first = new Map<string, string>();
    for (const [i, robot] of robots) {
      const value = robot[key];
      if (first.has(value)) {
        found.push(
          diag(code, `${robot.id} and ${first.get(value)} both have the ${key} '${value}'`, {
            path: `entities[${i}].${key}`,
            entity: robot.id,
            observed: value,
            next_action: `Give each robot its own ${key}, such as left_ and right_.`,
          }),
        );
      } else {
        first.set(value, robot.id);
      }
    }
  }
  if (robots.length > 1) {
    const prefixes = robots
      .filter(([, r]) => r.prefix)
      .map(([, r]) => [r.prefix, r.id] as const)
      .sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] < b[1] ? -1 : 1));
    for (let i = 0; i + 1 < prefixes.length; i += 1) {
      const [[a, aId], [b, bId]] = [prefixes[i], prefixes[i + 1]];
      if (a !== b && b.startsWith(a)) {
        found.push(
          diag("SCENE_PREFIX_OVERLAP", `${bId}'s prefix ${b} starts with ${aId}'s ${a}: their link names can meet`, {
            severity: "warning",
            entity: bId,
            observed: b,
            next_action: "Choose prefixes that do not start one another.",
          }),
        );
      }
    }
  }
  return found;
}

export const errorsOf = (found: Diagnostic[]) => found.filter((d) => d.severity === "error");

// Stations ----------------------------------------------------------------------------------

/** The entity and everything under it, in the file's order. */
export function descendants(scene: Scene, id: string): Entity[] {
  const inside = new Set([id]);
  let changed = true;
  while (changed) {
    changed = false;
    for (const e of scene.entities) {
      if (e.parent && inside.has(e.parent.entity) && !inside.has(e.id)) {
        inside.add(e.id);
        changed = true;
      }
    }
  }
  return scene.entities.filter((e) => inside.has(e.id));
}

/** old_conveyor -> new_conveyor; conveyor -> new_conveyor. */
export function renamed(name: string, old: string, next: string, sep = "_"): string {
  if (name === old) return next;
  if (name.startsWith(old + sep)) return next + name.slice(old.length);
  return next + sep + name;
}

/** A copy of the station ``group`` named ``next``, placed by ``transform`` in the same parent. */
export function duplicate(scene: Scene, group: string, next: string, transform: Transform): Scene {
  const members = descendants(scene, group);
  if (!members.some((e) => e.id === group)) throw new Error(`no entity ${group}`);
  const ids = new Map(members.map((e) => [e.id, renamed(e.id, group, next)]));
  const copies = members.map((entity) => {
    const copy = structuredClone(entity) as Entity;
    copy.id = ids.get(entity.id)!;
    if (entity.parent && ids.has(entity.parent.entity)) {
      copy.parent = { ...entity.parent, entity: ids.get(entity.parent.entity)! };
    }
    if (entity.id === group) copy.transform = structuredClone(transform);
    if (copy.kind === "robot" && entity.kind === "robot") {
      const stem = entity.prefix.replace(/_+$/, "");
      copy.prefix = stem ? `${renamed(stem, group, next)}_` : `${next}_`;
      copy.namespace = entity.namespace.startsWith(`${group}_`)
        ? renamed(entity.namespace, group, next)
        : renamed(entity.namespace, group, next, "/");
    }
    return copy;
  });
  return { ...scene, entities: [...scene.entities, ...copies] };
}

// Targets -----------------------------------------------------------------------------------

export interface Capability {
  target: string;
  holds: "whole_cell" | "per_robot" | "unsupported";
  note: string;
  robots: string[];
  omits: string[];
}

const CAPABILITIES: Omit<Capability, "robots" | "omits">[] = [
  {
    target: "cell_urdf",
    holds: "whole_cell",
    note: "One URDF of every entity and robot under one world link (this module). Fixtures as envelopes or meshes, sensors as frames; controllers stay per robot.",
  },
  {
    target: "ros2_description",
    holds: "per_robot",
    note: "One package per robot entity, from its assembly. Launch them in the robots' namespaces and place them with the cell's TF.",
  },
  {
    target: "portable_urdf",
    holds: "per_robot",
    note: "One bundle per robot entity. The cell URDF can go beside them.",
  },
  {
    target: "mjcf",
    holds: "per_robot",
    note: "One MuJoCo model per robot entity (#253); a cell model is not written yet.",
  },
  {
    target: "usd",
    holds: "per_robot",
    note: "One OpenUSD stage per robot entity (#255); a cell stage is not written yet.",
  },
  {
    target: "sdf",
    holds: "unsupported",
    note: "No SDF exporter yet (#254). Use the cell URDF.",
  },
];

export function capabilities(scene: Scene): Capability[] {
  const ids = (test: (e: Entity) => boolean) => scene.entities.filter(test).map((e) => e.id);
  const sensors = ids((e) => e.kind === "sensor");
  const conveyors = ids((e) => e.kind === "fixture" && e.role === "conveyor");
  const meshes = ids((e) => e.kind === "fixture" && !!e.mesh);
  const robots = ids((e) => e.kind === "robot");
  return CAPABILITIES.map((target) => {
    const omits: string[] = [];
    if (sensors.length) omits.push(`sensor behaviour and plugins of ${sensors.join(", ")}`);
    if (conveyors.length) omits.push(`belt motion of ${conveyors.join(", ")}`);
    if (target.holds === "per_robot") {
      const fixtures = ids((e) => e.kind !== "robot" && e.kind !== "group");
      if (fixtures.length) omits.push(`${fixtures.length} fixtures, sensors and targets`);
    }
    if (target.holds !== "unsupported" && meshes.length) {
      omits.push(`the private meshes of ${meshes.join(", ")} unless you add them`);
    }
    return { ...target, robots: target.holds !== "unsupported" ? robots : [], omits };
  });
}

export function emptyScene(id = "workcell"): Scene {
  return { schema: SCHEMA, version: VERSION, id, units: { length: "m", angle: "rad" }, entities: [] };
}
