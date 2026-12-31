/**
 * The workcell designer's state (#328): a scene (#263), what is selected, and the steps to undo.
 * Pure functions, so that every edit is the same with a mouse, a keyboard or a test. The page
 * shows millimetres and degrees; the scene keeps metres and radians, converted here once.
 */
import type { PartIds } from "./api";
import {
  compose,
  descendants,
  duplicate,
  emptyScene,
  framesOf,
  IDENTITY,
  poseOf,
  rpyOf,
  rpyOfMatrix,
  shapeHeight,
  type Entity,
  type Mesh,
  type Fixture,
  type Kind,
  type Robot,
  type Role,
  type Scene,
  type Transform,
} from "./scene";

export const STORAGE_KEY = "rdsa.workcell"; // this browser only: nothing leaves it
export const HISTORY = 100; // steps that can be undone

export interface Workcell {
  scene: Scene;
  selected: string | null;
  past: Scene[];
  future: Scene[];
}

export const start = (scene: Scene = emptyScene()): Workcell => ({
  scene,
  selected: scene.entities[0]?.id ?? null,
  past: [],
  future: [],
});

/** One edit: the scene before it can be had back with undo. */
export function edit(state: Workcell, scene: Scene, selected = state.selected): Workcell {
  if (scene === state.scene) return state;
  return {
    scene,
    selected,
    past: [...state.past, state.scene].slice(-HISTORY),
    future: [],
  };
}

export function undo(state: Workcell): Workcell {
  const before = state.past[state.past.length - 1];
  if (!before) return state;
  return {
    scene: before,
    selected: keep(before, state.selected),
    past: state.past.slice(0, -1),
    future: [state.scene, ...state.future],
  };
}

export function redo(state: Workcell): Workcell {
  const [next, ...rest] = state.future;
  if (!next) return state;
  return {
    scene: next,
    selected: keep(next, state.selected),
    past: [...state.past, state.scene],
    future: rest,
  };
}

const keep = (scene: Scene, id: string | null) =>
  id && scene.entities.some((e) => e.id === id) ? id : (scene.entities[0]?.id ?? null);

// Units -------------------------------------------------------------------------------------

/** Metres to the millimetres shown, without the float dust of 0.1 * 1000. */
export const mm = (m: number) => Number((m * 1000).toFixed(6)) + 0;
export const deg = (rad: number) => Number(((rad * 180) / Math.PI).toFixed(6)) + 0;
export const metres = (millimetres: number) => millimetres / 1000;
export const radians = (degrees: number) => (degrees * Math.PI) / 180;

/** A number typed in a field: a plain decimal, or null, as for "12 inch" or "". */
export function readNumber(text: string): number | null {
  if (!/^\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*$/.test(text)) return null;
  const value = Number(text);
  return Number.isFinite(value) ? value : null;
}

/** Rounds to the nearest step, in mm; a step of 0 leaves the value. */
export const snap = (value: number, step: number) =>
  step > 0 ? Math.round(value / step) * step + 0 : value;

/** Position in mm and rotation in degrees of a transform, as the page shows them. */
export function shown(t: Transform): { xyz: number[]; rpy: number[] } {
  return { xyz: t.translation_m.map(mm), rpy: rpyOf(t).map(deg) };
}

export function transformOf(xyzMm: number[], rpyDeg: number[]): Transform {
  return {
    translation_m: xyzMm.map(metres) as [number, number, number],
    rpy_rad: rpyDeg.map(radians) as [number, number, number],
  };
}

// Edits -------------------------------------------------------------------------------------

const replace = (scene: Scene, id: string, change: (e: Entity) => Entity): Scene => ({
  ...scene,
  entities: scene.entities.map((e) => (e.id === id ? change(e) : e)),
});

export const find = (scene: Scene, id: string | null) =>
  scene.entities.find((e) => e.id === id) ?? null;

/** A locked fixture keeps its place: it moves only with its parent. */
export const isLocked = (entity: Entity | null) => entity?.kind === "fixture" && !!entity.locked;

export function setTransform(state: Workcell, id: string, transform: Transform): Workcell {
  const entity = find(state.scene, id);
  if (!entity || isLocked(entity)) return state;
  return edit(state, replace(state.scene, id, (e) => ({ ...e, transform })));
}

/** Moves an entity by a step along one axis of its parent frame, in mm. The keyboard's way
 * of dragging. */
export function nudge(state: Workcell, id: string, axis: 0 | 1 | 2, stepMm: number): Workcell {
  const entity = find(state.scene, id);
  if (!entity) return state;
  const xyz = [...entity.transform.translation_m];
  xyz[axis] = metres(snap(mm(xyz[axis]) + stepMm, Math.abs(stepMm)));
  return setTransform(state, id, {
    translation_m: xyz as [number, number, number],
    rpy_rad: rpyOf(entity.transform),
  });
}

export function update(state: Workcell, id: string, change: Partial<Entity>): Workcell {
  return edit(state, replace(state.scene, id, (e) => ({ ...e, ...change }) as Entity));
}

export function setParent(state: Workcell, id: string, entity: string | null, frame = "origin"): Workcell {
  return update(state, id, { parent: entity ? { entity, frame } : null });
}

/** Renames an entity and every reference to it. */
export function rename(state: Workcell, id: string, next: string): Workcell {
  if (!next || next === id || find(state.scene, next)) return state;
  const scene: Scene = {
    ...state.scene,
    entities: state.scene.entities.map((e) => ({
      ...e,
      id: e.id === id ? next : e.id,
      parent: e.parent?.entity === id ? { ...e.parent, entity: next } : e.parent,
    })),
  };
  return edit(state, scene, next);
}

/** Removes an entity and everything attached under it. */
export function remove(state: Workcell, id: string): Workcell {
  const gone = new Set(descendants(state.scene, id).map((e) => e.id));
  const scene = { ...state.scene, entities: state.scene.entities.filter((e) => !gone.has(e.id)) };
  return edit(state, scene, keep(scene, find(state.scene, id)?.parent?.entity ?? null));
}

/** An id like base, base_2, base_3 that the scene does not have yet. */
export function freeId(scene: Scene, base: string): string {
  const ids = new Set(scene.entities.map((e) => e.id));
  if (!ids.has(base)) return base;
  for (let n = 2; ; n += 1) if (!ids.has(`${base}_${n}`)) return `${base}_${n}`;
}

const ZERO: Transform = { translation_m: [0, 0, 0], rpy_rad: [0, 0, 0] };

/** The parent frame a new entity goes on: the top of a selected fixture, else its origin. */
function hostOf(scene: Scene, selected: string | null) {
  const host = find(scene, selected);
  if (!host || host.kind === "robot" || host.kind === "sensor" || host.kind === "target") {
    return host?.parent ?? null;
  }
  return { entity: host.id, frame: framesOf(host).includes("top") ? "top" : "origin" };
}

/** Default sizes of new envelopes, in m: a start the engineer measures and corrects. */
export const ENVELOPES: Record<Role, [number, number, number]> = {
  conveyor: [2, 0.5, 0.8],
  pallet: [1.2, 0.8, 0.144],
  table: [1.2, 0.8, 0.75],
  fence: [2, 0.05, 2],
  pedestal: [0.4, 0.4, 0.5],
  other: [0.5, 0.5, 0.5],
};

export function addFixture(state: Workcell, role: Role): Workcell {
  const id = freeId(state.scene, role);
  const fixture: Fixture = {
    kind: "fixture",
    id,
    role,
    parent: hostOf(state.scene, state.selected),
    transform: ZERO,
    shape: { type: "box", size_m: [...ENVELOPES[role]] },
  };
  return edit(state, { ...state.scene, entities: [...state.scene.entities, fixture] }, id);
}

export function addEntity(state: Workcell, kind: Exclude<Kind, "robot" | "fixture">): Workcell {
  const id = freeId(state.scene, kind === "group" ? "station" : kind === "sensor" ? "camera" : "pick");
  const parent = kind === "group" ? null : hostOf(state.scene, state.selected);
  const entity: Entity =
    kind === "sensor"
      ? { kind, id, parent, transform: ZERO, sensor: "camera", extrinsics: "user_supplied" }
      : { kind, id, parent, transform: ZERO };
  return edit(state, { ...state.scene, entities: [...state.scene.entities, entity] }, id);
}

/** An AssemblySpec of catalog parts from the floor up, as the Assembly Builder joins them. */
export function assemblyOf(ids: PartIds): Record<string, unknown> {
  const instances: Record<string, unknown>[] = [];
  let below: string | null = null;
  for (const kind of ["base", "arm", "end_effector"] as const) {
    const part = ids[kind];
    if (!part) continue;
    instances.push({
      id: kind,
      source: { kind: "catalog", part },
      ...(below ? { parent: { instance: below, frame: "flange" } } : {}),
      transform: { translation_m: [0, 0, 0], rpy_rad: [0, 0, 0] },
    });
    below = kind;
  }
  return { schema: "rdsa.assembly-spec", version: "1.0", instances };
}

/** The catalog parts of an assembly that assemblyOf wrote, or null for any other: those
 * resolve in the app or over MCP, not on this page. */
export function partsOf(assembly: Record<string, unknown>): PartIds | null {
  const instances = (assembly.instances ?? []) as {
    id: string;
    source?: { kind?: string; part?: string };
    transform?: Transform;
  }[];
  const ids: PartIds = {};
  for (const instance of instances) {
    const zero = instance.transform?.translation_m?.every((v) => v === 0) &&
      (instance.transform?.rpy_rad ?? [1]).every((v) => v === 0);
    if (!["base", "arm", "end_effector"].includes(instance.id) || instance.source?.kind !== "catalog" || !zero) {
      return null;
    }
    ids[instance.id as keyof PartIds] = instance.source.part;
  }
  return ids.arm ? ids : null;
}

export function addRobot(state: Workcell, ids: PartIds): Workcell {
  const id = freeId(state.scene, "robot");
  const robot: Robot = {
    kind: "robot",
    id,
    parent: hostOf(state.scene, state.selected),
    transform: ZERO,
    assembly: assemblyOf(ids),
    prefix: `${id}_`,
    namespace: id,
  };
  return edit(state, { ...state.scene, entities: [...state.scene.entities, robot] }, id);
}

/** Copies a station beside itself: one step further along y than its size, by default. */
export function duplicateStation(state: Workcell, id: string, offsetMm: [number, number, number]): Workcell {
  const station = find(state.scene, id);
  if (!station) return state;
  const next = nextName(station.id, state.scene);
  const [x, y, z] = station.transform.translation_m;
  const scene = duplicate(state.scene, id, next, {
    translation_m: [x + metres(offsetMm[0]), y + metres(offsetMm[1]), z + metres(offsetMm[2])],
    rpy_rad: rpyOf(station.transform),
  });
  return edit(state, scene, next);
}

/** station_a -> station_b, cell -> cell_2: the name a copy gets. */
export function nextName(id: string, scene: Scene): string {
  const letter = /^(.*_)([a-y])$/.exec(id);
  if (letter) {
    const candidate = `${letter[1]}${String.fromCharCode(letter[2].charCodeAt(0) + 1)}`;
    if (!find(scene, candidate)) return candidate;
  }
  return freeId(scene, `${id}_2`);
}

/** Gives a fixture the user's mesh in place of its envelope. What stood on the envelope's top,
 * which a mesh does not have, goes on its origin at the same height: nothing moves in world. */
export function withMesh(state: Workcell, id: string, mesh: Mesh): Workcell {
  const fixture = find(state.scene, id);
  if (fixture?.kind !== "fixture") return state;
  const height = fixture.shape ? shapeHeight(fixture.shape) : 0;
  const scene: Scene = {
    ...state.scene,
    entities: state.scene.entities.map((e) => {
      if (e.id === id) {
        const next: Fixture = { ...fixture, mesh };
        delete next.shape;
        return next;
      }
      if (e.parent?.entity !== id || e.parent.frame !== "top") return e;
      const lifted = compose([IDENTITY, [0, 0, height]], poseOf(e.transform));
      return {
        ...e,
        parent: { entity: id, frame: "origin" },
        transform: { translation_m: lifted[1], rpy_rad: rpyOfMatrix(lifted[0]) },
      };
    }),
  };
  return edit(state, scene);
}
