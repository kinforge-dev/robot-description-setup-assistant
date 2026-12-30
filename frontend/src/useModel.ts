import { useEffect, useRef, useState, type MutableRefObject } from "react";
import * as THREE from "three";
import URDFLoader, { type URDFRobot } from "urdf-loader";
import { disposeObject3D, LINEAR_COLORS, prepareMaterials } from "./materials";
import { missingMeshNames } from "./meshError";
import { customKey, loadCustomMesh } from "./customMesh";
import { keptMesh } from "./meshCache";
import { getGltfLoader, loadManifest, optGlbUrl } from "./meshOpt";
import { resolvePackageUrl } from "./meshUrl";
import type { Stage } from "./stage";

/** The box around everything that is shown. */
export function visibleBox(root: THREE.Object3D): THREE.Box3 {
  root.updateMatrixWorld(true);
  const box = new THREE.Box3();
  root.traverseVisible((object) => {
    const mesh = object as THREE.Mesh;
    if (!mesh.isMesh) return;
    mesh.geometry.computeBoundingBox();
    box.union(
      mesh.geometry.boundingBox!.clone().applyMatrix4(mesh.matrixWorld),
    );
  });
  return box;
}

/** Marks a collision mesh that has its see-through red material already. */
const COLLIDER_LOOK = "rdsaColliderLook";

function colliders(root: THREE.Object3D): THREE.Object3D[] {
  const found: THREE.Object3D[] = [];
  root.traverse((object) => {
    if ((object as { isURDFCollider?: boolean }).isURDFCollider) {
      found.push(object);
    }
  });
  return found;
}

export interface ModelOptions {
  urdfXml: string;
  meshBase: string;
  reload?: string; // the model loads again when this changes, such as the key of the pose
  collision: boolean; // loads the collision shapes too
  showGrid: boolean;
  showCollision: boolean;
  /** As soon as the robot is read, before its meshes are in. */
  onRobot: (robot: URDFRobot) => void;
}

/**
 * The model on the stage: its meshes, hidden until all of them are in so that it appears at
 * once, and the grid and the collision shapes as the buttons say.
 */
export function useModel(
  stageRef: MutableRefObject<Stage | null>,
  robotRef: MutableRefObject<URDFRobot | null>, // the robot while it is on the stage
  { urdfXml, meshBase, reload, collision, showGrid, showCollision, onRobot }: ModelOptions,
) {
  const assemblyRef = useRef<THREE.Group | null>(null);
  const [loading, setLoading] = useState(true);
  // File names of meshes that failed to load. The rest of the robot still shows.
  const [meshErrors, setMeshErrors] = useState<string[]>([]);
  // A new scene starts as the buttons say, also when React batches its loading state away.
  const showGridRef = useRef(showGrid);
  showGridRef.current = showGrid;
  const showCollisionRef = useRef(showCollision);
  showCollisionRef.current = showCollision;
  const onRobotRef = useRef(onRobot);
  onRobotRef.current = onRobot;

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage || !urdfXml) return;
    setLoading(true);
    setMeshErrors([]);

    // In a group rotated from Z-up (URDF) to Y-up (three.js).
    const assembly = new THREE.Group();
    assembly.rotation.x = -Math.PI / 2;
    assembly.visible = false;
    stage.scene.add(assembly);
    assemblyRef.current = assembly;

    // The loader's loadMeshCb is wrapped to count outstanding loads (more
    // reliable than LoadingManager.onLoad in this urdf-loader version).
    let pending = 0;
    const failed: string[] = [];
    let parsed = false;
    let revealed = false;
    let disposed = false;
    let revealTimer = 0;

    // Runs again for meshes that come after the safety net showed the model.
    const reveal = () => {
      if (disposed) return;
      const first = !revealed;
      revealed = true;
      window.clearTimeout(revealTimer);
      prepareMaterials(assembly);
      for (const collider of colliders(assembly)) {
        collider.visible = showCollisionRef.current;
        collider.traverse((object) => {
          const mesh = object as THREE.Mesh;
          if (!mesh.isMesh || mesh.userData[COLLIDER_LOOK]) return;
          mesh.userData[COLLIDER_LOOK] = true;
          mesh.castShadow = false;
          mesh.material = new THREE.MeshBasicMaterial({
            color: 0xe5484d,
            transparent: true,
            opacity: 0.3,
            depthWrite: false,
          });
        });
      }
      assembly.visible = true;
      stage.showGrid(showGridRef.current);
      // Later the user may have moved the camera.
      if (first) stage.fit(visibleBox(assembly));
      else stage.redraw();
      setLoading(false);
      setMeshErrors(missingMeshNames(failed));
    };
    const maybeReveal = () => {
      if (parsed && pending === 0) reveal();
    };

    const loader = new URDFLoader();
    loader.packages = (pkg: string) =>
      resolvePackageUrl(meshBase, `package://${pkg}`);
    loader.parseCollision = collision;
    const loadSource = loader.loadMeshCb;
    loader.loadMeshCb = (
      path: string,
      manager: THREE.LoadingManager,
      material: THREE.Material,
      done: (mesh: THREE.Object3D, err?: Error) => void,
    ) => {
      pending += 1;
      const settle = (mesh: THREE.Object3D, err?: Error) => {
        if (err) {
          console.warn(`Viewer3D: mesh failed to load: ${path}`, err);
          failed.push(path);
        }
        done(mesh, err);
        pending -= 1;
        maybeReveal();
      };
      const own = customKey(path, meshBase);
      if (own) {
        loadCustomMesh(own, material, settle);
        return;
      }
      const fromSource = () =>
        loadSource.call(loader, path, manager, material, (mesh, err) => {
          if (/\.dae$/i.test(path)) {
            mesh?.traverse((o) => (o.userData[LINEAR_COLORS] = true));
          }
          settle(mesh, err);
        });
      // Prefer the pre-optimized GLB when the manifest lists one. The manifest never fails.
      void loadManifest().then(() => {
        const glb = optGlbUrl(path);
        if (!glb) return fromSource();
        keptMesh(glb, (url) => getGltfLoader().loadAsync(url).then((gltf) => gltf.scene)).then(
          (scene) => {
            // An .stl file has no colors. They are in the URDF.
            if (/\.stl$/i.test(path)) {
              scene.traverse((o) => {
                if ((o as THREE.Mesh).isMesh) (o as THREE.Mesh).material = material;
              });
            }
            settle(scene);
          },
          (err) => {
            console.warn(`Viewer3D: optimized GLB failed, using source: ${glb}`, err);
            fromSource();
          },
        );
      });
    };

    const robot = loader.parse(urdfXml);
    assembly.add(robot);
    robotRef.current = robot;
    onRobotRef.current(robot);

    parsed = true;
    // Safety net: reveal anyway after a while.
    revealTimer = window.setTimeout(() => {
      if (!revealed) reveal();
    }, 15000);
    maybeReveal();

    return () => {
      disposed = true;
      window.clearTimeout(revealTimer);
      stage.scene.remove(assembly);
      disposeObject3D(assembly);
      stage.redraw();
      robotRef.current = null;
      assemblyRef.current = null;
    };
  }, [stageRef, robotRef, urdfXml, meshBase, reload, collision]);

  useEffect(() => {
    if (loading || !assemblyRef.current) return;
    for (const collider of colliders(assemblyRef.current)) {
      collider.visible = showCollision;
    }
    stageRef.current?.redraw();
  }, [stageRef, showCollision, loading]);

  useEffect(() => {
    if (!loading) stageRef.current?.showGrid(showGrid);
  }, [stageRef, showGrid, loading]);

  return { assemblyRef, loading, meshErrors };
}
