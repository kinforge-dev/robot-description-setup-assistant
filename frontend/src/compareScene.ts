/**
 * What the comparison view (#313) draws: two revisions of one robot read from their URDF text,
 * at the same joint values, the baseline as a see-through wireframe and the candidate solid, so
 * that the two differ by more than color. A selected change gets a triad at its old and new
 * frame and an arrow for each frame that moved.
 *
 * Loading is cancellable: a load that is no longer wanted frees what it made, and a mesh that
 * does not come is listed, never drawn as a guess.
 */
import * as THREE from "three";
import { OBJLoader } from "three/examples/jsm/loaders/OBJLoader.js";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import URDFLoader, { type URDFRobot } from "urdf-loader";
import { disposeObject3D } from "./materials";
import type { Vector3 } from "./modelDiff";

export type Side = "before" | "after";

/** Patterns, not only colors: the legend names them. */
export const LOOK: Record<Side, { color: number; text: string }> = {
  before: { color: 0x2f6fde, text: "Before: see-through wireframe, dashed triads" },
  after: { color: 0xd9822b, text: "After: solid, full triads" },
};
const HIGHLIGHT = 0xe5484d;
const COLLISION = 0x8b5cf6;

export class LoadError extends Error {}

export interface Loaded {
  robot: URDFRobot;
  /** Mesh files that are not drawn, by the name the URDF gives them. */
  missing: string[];
}

const basename = (path: string) => path.split(/[\\/]/).pop() ?? path;

/** A mesh from files the user gave, by its file name: STL or OBJ. */
function meshFrom(bytes: Uint8Array, path: string, material: THREE.Material): THREE.Object3D | null {
  const buffer = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer;
  if (/\.stl$/i.test(path)) return new THREE.Mesh(new STLLoader().parse(buffer), material);
  if (/\.obj$/i.test(path)) return new OBJLoader().parse(new TextDecoder().decode(bytes));
  return null;
}

/**
 * One revision, with its visual and collision geometry. Meshes come only from `meshes`, by file
 * name; nothing is fetched, so a file opened from disk never leaves the browser. Rejects with a
 * LoadError for text that is not URDF, and with an AbortError once `signal` aborts.
 */
export function loadRevision(text: string, meshes: ReadonlyMap<string, Uint8Array>, signal?: AbortSignal): Promise<Loaded> {
  return new Promise((resolve, reject) => {
    // urdf-loader reads the XML: no other parse of the user's text here.
    if (!/<robot[\s>]/.test(text)) {
      reject(new LoadError("This file is not URDF: it has no <robot> element."));
      return;
    }
    const missing: string[] = [];
    let pending = 0;
    let parsed = false;
    let robot: URDFRobot | null = null;
    const finish = () => {
      if (!parsed || pending || !robot) return;
      signal?.removeEventListener("abort", abort);
      if (signal?.aborted) return;
      resolve({ robot, missing: [...new Set(missing)].sort() });
    };
    const abort = () => {
      if (robot) disposeObject3D(robot);
      reject(new DOMException("The load was cancelled.", "AbortError"));
    };
    if (signal?.aborted) return abort();
    signal?.addEventListener("abort", abort, { once: true });

    const loader = new URDFLoader();
    loader.parseCollision = true;
    loader.packages = (pkg: string) => `package://${pkg}`;
    loader.loadMeshCb = (path, _manager, material, done) => {
      pending += 1;
      // Each mesh arrives later than parse() returns, as a fetched one would.
      queueMicrotask(() => {
        const bytes = meshes.get(basename(path));
        let mesh: THREE.Object3D | null = null;
        try {
          mesh = bytes ? meshFrom(bytes, path, material) : null;
        } catch {
          mesh = null;
        }
        if (!mesh) missing.push(path.replace(/^package:\/\/package:\/\//, "package://"));
        done(mesh ?? new THREE.Object3D());
        pending -= 1;
        finish();
      });
    };
    try {
      robot = loader.parse(text);
      if (!Object.keys(robot.links).length) throw new Error("it has no link, or its XML does not parse");
    } catch (e) {
      if (robot) disposeObject3D(robot);
      robot = null;
      signal?.removeEventListener("abort", abort);
      reject(new LoadError(`This file is not URDF that can be read: ${(e as Error).message}.`));
      return;
    }
    parsed = true;
    finish();
  });
}

const isVisual = (o: THREE.Object3D) => (o as { isURDFVisual?: boolean }).isURDFVisual === true;
const isCollider = (o: THREE.Object3D) => (o as { isURDFCollider?: boolean }).isURDFCollider === true;
const isLink = (o: THREE.Object3D) => (o as { isURDFLink?: boolean }).isURDFLink === true;

/** The link that a visual or collision element hangs from. */
function linkAbove(o: THREE.Object3D): string | null {
  for (let p: THREE.Object3D | null = o.parent; p; p = p.parent) if (isLink(p)) return p.name;
  return null;
}

/** Each mesh its own material in the look of its side, so that a highlight touches one link. */
export function styleRevision(robot: URDFRobot, side: Side): void {
  robot.traverse((o) => {
    const mesh = o as THREE.Mesh;
    if (!mesh.isMesh) return;
    let collider = false;
    for (let p: THREE.Object3D | null = mesh; p; p = p.parent) if (isCollider(p)) collider = true;
    const old = mesh.material;
    mesh.material =
      side === "before"
        ? new THREE.MeshBasicMaterial({ color: collider ? COLLISION : LOOK.before.color, wireframe: true, transparent: true, opacity: 0.55, depthWrite: false })
        : new THREE.MeshStandardMaterial({
            color: collider ? COLLISION : LOOK.after.color,
            roughness: 0.6,
            metalness: 0,
            transparent: collider,
            opacity: collider ? 0.45 : 1,
            depthWrite: !collider,
          });
    mesh.userData.side = side;
    mesh.userData.link = linkAbove(mesh);
    mesh.castShadow = side === "after" && !collider;
    for (const m of [old].flat()) m?.dispose();
  });
}

export interface Visibility {
  visual: boolean;
  collision: boolean;
  /** Only these links, or all. */
  only?: ReadonlySet<string> | null;
  /** Never these links: their pairing is a guess. */
  hide?: ReadonlySet<string> | null;
}

/** Which geometry shows: visual, collision, and which links. */
export function showGeometry(robot: URDFRobot, v: Visibility): void {
  robot.traverse((o) => {
    if (!isVisual(o) && !isCollider(o)) return;
    const link = linkAbove(o) ?? "";
    const layer = isVisual(o) ? v.visual : v.collision;
    o.visible = layer && (!v.only || v.only.has(link)) && !v.hide?.has(link);
  });
}

/** Marks the geometry of some links, or none. */
export function highlight(robot: URDFRobot, links: ReadonlySet<string>): void {
  robot.traverse((o) => {
    const mesh = o as THREE.Mesh;
    if (!mesh.isMesh) return;
    const on = links.has(mesh.userData.link as string);
    const m = mesh.material as THREE.MeshBasicMaterial & Partial<THREE.MeshStandardMaterial>;
    if (m.emissive) m.emissive.setHex(on ? HIGHLIGHT : 0x000000);
    if (mesh.userData.side === "before") m.opacity = on ? 0.95 : 0.55;
  });
}

/** Both revisions at the same joint values; a joint not named is at 0, as in the diff. */
export function setJoints(robot: URDFRobot, joints: Record<string, number>): void {
  for (const [name, joint] of Object.entries(robot.joints)) {
    if ((joint as { mimicJoint?: string }).mimicJoint) continue; // follows its lead
    if (joint.jointType === "fixed") continue;
    robot.setJointValue(name, joints[name] ?? 0);
  }
  robot.updateMatrixWorld(true);
}

/** The object of a link, joint or frame by its name, or null. */
export function objectOf(robot: URDFRobot, name: string): THREE.Object3D | null {
  return robot.links[name] ?? robot.joints[name] ?? robot.frames?.[name] ?? null;
}

/** The link whose geometry a change is about: a joint's child, or the named link. */
export function linkOf(robot: URDFRobot, kind: string, name: string): string | null {
  if (kind === "joint") {
    const joint = robot.joints[name];
    const child = joint?.children.find(isLink);
    return child?.name ?? null;
  }
  return robot.links[name] ? name : null;
}

/** The links on and under a link: what moves with a joint. */
export function linksUnder(robot: URDFRobot, link: string): Set<string> {
  const found = new Set<string>();
  robot.links[link]?.traverse((o) => {
    if (isLink(o)) found.add(o.name);
  });
  return found;
}

/** A pose in the robot's root frame (ROS axes), as a matrix. */
export function inRoot(robot: URDFRobot, object: THREE.Object3D): THREE.Matrix4 {
  robot.updateMatrixWorld(true);
  return robot.matrixWorld.clone().invert().multiply(object.matrixWorld);
}

/** Three axes, red green blue for x y z; dashed for the baseline so that print and color-blind eyes tell them apart. */
export function triad(size: number, side: Side): THREE.Group {
  const group = new THREE.Group();
  group.userData.overlay = true;
  const colors = [0xd0202e, 0x2a9d3f, 0x2563eb];
  for (let i = 0; i < 3; i++) {
    const end = new THREE.Vector3();
    end.setComponent(i, size);
    const geometry = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), end]);
    const material =
      side === "before"
        ? new THREE.LineDashedMaterial({ color: colors[i], dashSize: size / 8, gapSize: size / 12, depthTest: false })
        : new THREE.LineBasicMaterial({ color: colors[i], depthTest: false });
    const line = new THREE.Line(geometry, material);
    if (side === "before") line.computeLineDistances();
    line.renderOrder = 10;
    group.add(line);
  }
  return group;
}

/** From where a frame was to where it is: never shorter than a visible stub. */
export function offsetArrow(from: Vector3, to: Vector3, scale: number): THREE.ArrowHelper | null {
  const a = new THREE.Vector3(...from);
  const b = new THREE.Vector3(...to);
  const length = a.distanceTo(b);
  if (!(length > 0)) return null;
  const arrow = new THREE.ArrowHelper(b.clone().sub(a).normalize(), a, length, HIGHLIGHT, Math.min(length * 0.4, scale * 0.3), Math.min(length * 0.25, scale * 0.15));
  arrow.userData.overlay = true;
  for (const child of arrow.children) {
    const m = (child as THREE.Mesh).material as THREE.Material;
    m.depthTest = false;
    child.renderOrder = 11;
  }
  return arrow;
}

/** A triad at a pose given as position and x y z w quaternion. */
export function triadAt(xyz: Vector3, quat: [number, number, number, number] | null | undefined, size: number, side: Side): THREE.Group {
  const t = triad(size, side);
  t.position.set(...xyz);
  if (quat) t.quaternion.set(...quat);
  return t;
}

/** The box around everything a change is about, at least `min` across so that a small change is not a zoom into nothing. */
export function boxAround(points: THREE.Vector3[], min: number): THREE.Box3 {
  const box = new THREE.Box3().setFromPoints(points);
  if (box.isEmpty()) return box;
  const size = box.getSize(new THREE.Vector3());
  const grow = new THREE.Vector3(Math.max(0, min - size.x), Math.max(0, min - size.y), Math.max(0, min - size.z)).multiplyScalar(0.5);
  return box.expandByVector(grow);
}

/** Frees a revision or an overlay and takes it off the stage. */
export function release(object: THREE.Object3D | null | undefined): void {
  if (!object) return;
  object.removeFromParent();
  disposeObject3D(object);
}
