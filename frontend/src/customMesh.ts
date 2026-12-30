/** The meshes of custom parts: files in the browser, never on a server. */
import * as THREE from "three";
import { ColladaLoader } from "three/examples/jsm/loaders/ColladaLoader.js";
import { OBJLoader } from "three/examples/jsm/loaders/OBJLoader.js";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import { CUSTOM_PACKAGE, jointAxis, linkMeshes, type CustomPart, type Vec3 } from "./custom";

/** "<part id>/<path>" -> the file. */
const files = new Map<string, Blob>();

export function registerMeshes(part: CustomPart): void {
  for (const file of part.files) files.set(`${part.id}/${file.path}`, file.data);
}

export function forgetMeshes(part: CustomPart): void {
  for (const file of part.files) files.delete(`${part.id}/${file.path}`);
}

/** "<part id>/<path>" if a resolved mesh address is that of a custom part. */
export function customKey(path: string, meshBase: string): string | null {
  const prefix = `${meshBase.replace(/\/$/, "")}/${CUSTOM_PACKAGE}/`;
  if (!path.startsWith(prefix)) return null;
  const key = path.slice(prefix.length);
  try {
    return decodeURI(key);
  } catch {
    return key; // a file name with a lone %, such as 50%.stl, as it is (#176)
  }
}

/** Reads one mesh file. A file without colors gets the material. */
export async function readMesh(
  name: string,
  data: Blob,
  material: THREE.Material = new THREE.MeshPhongMaterial({ color: 0xb3b3b8 }),
): Promise<THREE.Object3D> {
  const lower = name.toLowerCase();
  // The parsers' own errors, such as "Offset is outside the bounds of the DataView", say
  // nothing to the user (#186).
  const unreadable = (what: string) => new Error(`${name} is not ${what} that can be read`);
  const hasShape = (object: THREE.Object3D) => {
    let found = false;
    object.traverse((o) => {
      const position = (o as THREE.Mesh).geometry?.getAttribute?.("position");
      if ((o as THREE.Mesh).isMesh && position && position.count > 0) found = true;
    });
    return found;
  };
  if (lower.endsWith(".stl")) {
    let mesh: THREE.Mesh;
    try {
      mesh = new THREE.Mesh(new STLLoader().parse(await data.arrayBuffer()), material);
    } catch {
      throw unreadable("an STL file");
    }
    if (!hasShape(mesh)) throw unreadable("an STL file");
    return mesh;
  }
  if (lower.endsWith(".obj")) {
    let object: THREE.Object3D;
    try {
      object = new OBJLoader().parse(await data.text());
    } catch {
      throw unreadable("an OBJ file");
    }
    if (!hasShape(object)) throw unreadable("an OBJ file");
    object.traverse((o) => {
      if ((o as THREE.Mesh).isMesh) (o as THREE.Mesh).material = material;
    });
    return object;
  }
  if (lower.endsWith(".dae")) {
    let collada: { scene: THREE.Object3D } | null = null;
    try {
      collada = new ColladaLoader().parse(await data.text(), "");
    } catch {
      collada = null;
    }
    if (!collada || !hasShape(collada.scene)) throw unreadable("a COLLADA (DAE) file");
    return collada.scene;
  }
  throw new Error(`${name}: only STL, DAE and OBJ files can be read`);
}

/** For urdf-loader: a mesh of a custom part, or an error if the browser no longer has it. */
export function loadCustomMesh(
  key: string,
  material: THREE.Material,
  done: (mesh: THREE.Object3D, err?: Error) => void,
): void {
  const data = files.get(key);
  if (!data) {
    done(null as unknown as THREE.Object3D, new Error(`${key} is not in this browser`));
    return;
  }
  readMesh(key, data, material).then(
    (mesh) => done(mesh),
    (err: Error) => done(null as unknown as THREE.Object3D, err),
  );
}

/** The box around a mesh, after a scale and a turn, in the frame of its link. */
export function meshBox(
  object: THREE.Object3D,
  scale: number,
  rpy: [number, number, number],
): THREE.Box3 {
  // As urdf-loader shows it: the turn and the URDF scale on groups around the mesh, and the mesh
  // with its own scale (that of a COLLADA <unit>), without its own turn. The mesh is not changed,
  // so the same one can be measured again with another scale.
  const placed = new THREE.Group();
  placed.rotation.set(rpy[0], rpy[1], rpy[2], "ZYX"); // URDF: roll about x, pitch about y, yaw about z
  placed.scale.setScalar(scale);
  const saved = { parent: object.parent, position: object.position.clone(), quaternion: object.quaternion.clone() };
  object.position.set(0, 0, 0);
  object.quaternion.identity();
  placed.add(object);
  placed.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(placed, true);
  placed.remove(object);
  object.position.copy(saved.position);
  object.quaternion.copy(saved.quaternion);
  saved.parent?.add(object);
  return box;
}

/** The box around the visual meshes of a link, in its frame, or null if it has none. */
export async function linkBox(
  urdf: string,
  link: string,
  id: string,
  files: ReadonlyMap<string, Blob>,
): Promise<THREE.Box3 | null> {
  const prefix = `package://${CUSTOM_PACKAGE}/${id}/`;
  const box = new THREE.Box3();
  for (const mesh of linkMeshes(urdf, link)) {
    const path = mesh.file.startsWith(prefix) ? mesh.file.slice(prefix.length) : mesh.file;
    const data = files.get(path);
    if (!data) continue;
    const object = await readMesh(path, data);
    // As urdf-loader shows it: the visual origin and the URDF scale on a group, and the mesh
    // with its own scale (that of a COLLADA <unit>) and no turn of its own.
    const visual = new THREE.Group();
    visual.scale.set(...mesh.scale);
    visual.rotation.set(mesh.rpy[0], mesh.rpy[1], mesh.rpy[2], "ZYX");
    visual.position.set(...mesh.xyz);
    object.position.set(0, 0, 0);
    object.quaternion.identity();
    visual.add(object);
    visual.updateMatrixWorld(true);
    box.union(new THREE.Box3().setFromObject(visual, true));
  }
  return box.isEmpty() ? null : box;
}

export interface ArmSnap {
  flangeXyz: Vec3; // the end face of the last link, on the axis of its joint
  flangeRpy: Vec3; // z out of that face
  lift: number; // what the arm's mount joint is raised by, so that its lowest point sits on the base
  end: boolean; // the last link has meshes, so the flange above is its end face
}

/** Where a gripper and a base go on an arm, from its meshes. */
export async function snapArm(
  urdf: string,
  tip: string,
  root: string,
  id: string,
  files: ReadonlyMap<string, Blob>,
): Promise<ArmSnap> {
  const end = await linkBox(urdf, tip, id, files);
  const snap: ArmSnap = { flangeXyz: [0, 0, 0], flangeRpy: [0, 0, 0], lift: 0, end: !!end };
  if (end) {
    const axis = new THREE.Vector3(...jointAxis(urdf, tip));
    const corners = [end.min, end.max].flatMap((a) =>
      [end.min, end.max].flatMap((b) =>
        [end.min, end.max].map((c) => new THREE.Vector3(a.x, b.y, c.z)),
      ),
    );
    const out = Math.max(...corners.map((c) => c.dot(axis)));
    const back = Math.max(...corners.map((c) => -c.dot(axis)));
    // The end of the link is on the side where it reaches further from its joint.
    const direction = out >= back ? axis : axis.clone().negate();
    snap.flangeXyz = direction.clone().multiplyScalar(Math.max(out, back)).toArray() as Vec3;
    const turn = new THREE.Euler().setFromQuaternion(
      new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 0, 1), direction),
      "ZYX",
    );
    snap.flangeRpy = [turn.x, turn.y, turn.z];
  }
  const bottom = await linkBox(urdf, root, id, files);
  if (bottom && Math.abs(bottom.min.z) > 0.001) snap.lift = -bottom.min.z;
  return snap;
}
