/** The meshes of custom parts: files in the browser, never on a server. */
import * as THREE from "three";
import { ColladaLoader } from "three/examples/jsm/loaders/ColladaLoader.js";
import { OBJLoader } from "three/examples/jsm/loaders/OBJLoader.js";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import { CUSTOM_PACKAGE, type CustomPart } from "./custom";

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
  return path.startsWith(prefix) ? decodeURI(path.slice(prefix.length)) : null;
}

/** Reads one mesh file. A file without colors gets the material. */
export async function readMesh(
  name: string,
  data: Blob,
  material: THREE.Material = new THREE.MeshPhongMaterial({ color: 0xb3b3b8 }),
): Promise<THREE.Object3D> {
  const lower = name.toLowerCase();
  if (lower.endsWith(".stl")) {
    const geometry = new STLLoader().parse(await data.arrayBuffer());
    return new THREE.Mesh(geometry, material);
  }
  if (lower.endsWith(".obj")) {
    const object = new OBJLoader().parse(await data.text());
    object.traverse((o) => {
      if ((o as THREE.Mesh).isMesh) (o as THREE.Mesh).material = material;
    });
    return object;
  }
  if (lower.endsWith(".dae")) {
    const collada = new ColladaLoader().parse(await data.text(), "");
    if (!collada) throw new Error(`${name} is not a COLLADA file`);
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
  const holder = new THREE.Group();
  holder.add(object);
  object.scale.setScalar(scale);
  // URDF turns about fixed axes: roll about x, then pitch about y, then yaw about z.
  object.rotation.set(rpy[0], rpy[1], rpy[2], "ZYX");
  holder.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(object, true);
  holder.remove(object);
  return box;
}
