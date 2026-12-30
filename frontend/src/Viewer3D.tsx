import { Axis3d, Box, Expand, Focus, Grid3x3 } from "lucide-react";
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
  type ReactNode,
} from "react";
import * as THREE from "three";
import URDFLoader, { type URDFRobot } from "urdf-loader";
import { JointControls } from "./JointControls";
import { DEFAULT_SOURCE, liveStatus, type LiveSource, type LiveState } from "./liveJoints";
import { compareRobots } from "./liveRobot";
import { disposeObject3D, LINEAR_COLORS, prepareMaterials } from "./materials";
import { missingMeshNames } from "./meshError";
import type { Frame } from "./custom";
import { customKey, loadCustomMesh } from "./customMesh";
import { keptMesh } from "./meshCache";
import { getGltfLoader, loadManifest, optGlbUrl } from "./meshOpt";
import { resolvePackageUrl } from "./meshUrl";
import { movableJoints } from "./movableJoints";
import {
  applyPose,
  homePose,
  jointRange,
  randomPose,
  randomPoseNote,
  type JointRange,
  type Pose,
  type SavedPose,
} from "./pose";
import { createStage, type Stage } from "./stage";
import { LoadingModel, ViewerFrame } from "./ViewerFrame";

/** The box around everything that is shown. */
function visibleBox(root: THREE.Object3D): THREE.Box3 {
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

interface Viewer3DProps {
  urdfXml: string;
  meshBase: string;
  poseKey?: string; // the pose stays while this does, as when a gripper is added to an arm
  savedPose?: MutableRefObject<SavedPose | null>; // to keep it when the view closes
  live?: LiveState | null; // null while the user moves the joints
  source?: LiveSource; // of the live joints
  children?: ReactNode; // shown in the panel, above the joints
  frames?: Frame[]; // shown as red, green and blue arrows for x, y and z
}

/** Red, green and blue arrows for x, y and z, seen through the model. */
function axes(length: number): THREE.Group {
  const group = new THREE.Group();
  const directions: [THREE.Vector3, number][] = [
    [new THREE.Vector3(1, 0, 0), 0xe5484d],
    [new THREE.Vector3(0, 1, 0), 0x30a46c],
    [new THREE.Vector3(0, 0, 1), 0x3e63dd],
  ];
  for (const [direction, color] of directions) {
    const arrow = new THREE.ArrowHelper(direction, new THREE.Vector3(), length, color, length * 0.25, length * 0.12);
    arrow.traverse((o) => {
      const material = (o as THREE.Mesh).material as THREE.Material | undefined;
      if (material) {
        material.depthTest = false;
        material.transparent = true;
      }
      o.renderOrder = 10;
    });
    group.add(arrow);
  }
  group.userData.rdsaFrame = true;
  return group;
}

export function Viewer3D({
  urdfXml,
  meshBase,
  poseKey,
  savedPose,
  live,
  source = DEFAULT_SOURCE,
  children,
  frames,
}: Viewer3DProps) {
  const [showFrames, setShowFrames] = useState(true);
  const frameKey = JSON.stringify(frames ?? []);
  const mountRef = useRef<HTMLDivElement>(null);
  const stageRef = useRef<Stage | null>(null);
  const robotRef = useRef<URDFRobot | null>(null);
  const assemblyRef = useRef<THREE.Group | null>(null);
  // Kept when a part is added, which loads the scene again.
  const ownPose = useRef<SavedPose | null>(null);
  const poseRef = savedPose ?? ownPose;
  const [ranges, setRanges] = useState<Record<string, JointRange>>({});
  const [pose, setPose] = useState<Pose>({});
  const [poseNote, setPoseNote] = useState(""); // about a random pose, until it changes
  const [showGrid, setShowGrid] = useState(true);
  const [showCollision, setShowCollision] = useState(false);
  // Collision geometry is loaded lazily — only after the user first asks for it.
  const [collisionEnabled, setCollisionEnabled] = useState(false);
  // The model is hidden until every mesh is in, so it appears all at once.
  const [loading, setLoading] = useState(true);
  // File names of meshes that failed to load. The rest of the robot still shows.
  const [meshErrors, setMeshErrors] = useState<string[]>([]);
  // A new scene starts as the buttons say, also when React batches its loading state away.
  const showGridRef = useRef(showGrid);
  showGridRef.current = showGrid;
  const showCollisionRef = useRef(showCollision);
  showCollisionRef.current = showCollision;

  // The estimate was for the last model. It stays when only the collision shapes are added.
  useEffect(() => setPoseNote(""), [urdfXml]);

  // One 3D stage for as long as the viewer is open, not one for each model (#196).
  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return;
    const stage = createStage(mount);
    stageRef.current = stage;
    return () => {
      stage.dispose();
      stageRef.current = null;
    };
  }, []);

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
    loader.parseCollision = collisionEnabled;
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
    const found = Object.fromEntries(
      movableJoints(robot).map((name) => [name, jointRange(robot, name)]),
    );
    const start = homePose(found);
    if (poseRef.current && poseRef.current.key === poseKey) {
      for (const [name, value] of Object.entries(poseRef.current.pose)) {
        if (name in found) start[name] = value;
      }
    }
    applyPose(robot, start);
    setRanges(found);
    setPose(start);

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
  }, [urdfXml, meshBase, poseKey, poseRef, collisionEnabled]);

  useEffect(() => {
    if (loading || !assemblyRef.current) return;
    for (const collider of colliders(assemblyRef.current)) {
      collider.visible = showCollision;
    }
    stageRef.current?.redraw();
  }, [showCollision, loading]);

  useEffect(() => {
    if (!loading) stageRef.current?.showGrid(showGrid);
  }, [showGrid, loading]);

  // After the model is in, so that the first view fits the robot and not the arrows.
  useEffect(() => {
    const robot = robotRef.current;
    if (loading || !robot || !showFrames) return;
    const added: THREE.Object3D[] = [];
    for (const { link, kind } of JSON.parse(frameKey) as Frame[]) {
      const at = robot.links[link];
      if (!at) continue;
      const helper = axes(kind === "flange" ? 0.12 : 0.07);
      at.add(helper);
      added.push(helper);
    }
    stageRef.current?.redraw();
    return () => {
      for (const helper of added) {
        helper.removeFromParent();
        disposeObject3D(helper);
      }
      stageRef.current?.redraw();
    };
  }, [frameKey, loading, showFrames]);

  const show = (next: Pose) => {
    if (!robotRef.current) return;
    applyPose(robotRef.current, next);
    poseRef.current = { key: poseKey, pose: next };
    setPose(next);
    setPoseNote("");
    stageRef.current?.redraw();
  };

  // For the joints of the model in view, so nothing remains of the last one.
  const description = live?.description;
  const match = useMemo(
    () =>
      description
        ? compareRobots(urdfXml, description, source.prefix, Object.keys(ranges), source.topic)
        : null,
    [description, urdfXml, source, ranges],
  );
  // Only for this pair of robots. Not the match itself: it is new whenever the scene is.
  const pair = description
    ? JSON.stringify([urdfXml, description, source.prefix, source.topic])
    : null;
  const [anyway, setAnyway] = useState<string | null>(null);
  const status = useMemo(
    () =>
      live
        ? liveStatus(live, Object.keys(ranges), source, match, pair !== null && pair === anyway)
        : null,
    [live, ranges, source, match, pair, anyway],
  );

  useEffect(() => {
    const robot = robotRef.current;
    if (!robot || !status || Object.keys(status.pose).length === 0) return;
    applyPose(robot, status.pose);
    setPose((old) => ({ ...old, ...status.pose }));
    setPoseNote("");
    stageRef.current?.redraw();
  }, [status]);

  const fitView = () => {
    if (assemblyRef.current) {
      stageRef.current?.fit(visibleBox(assemblyRef.current));
    }
  };

  /** A big move can leave the picture, so the camera follows. */
  const showWhole = (next: Pose) => {
    show(next);
    if (assemblyRef.current) {
      stageRef.current?.fit(visibleBox(assemblyRef.current), true);
    }
  };

  const toggleFullscreen = () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void mountRef.current?.closest(".viewer3d")?.requestFullscreen();
  };

  return (
    <ViewerFrame
      stage={
        <>
          <div ref={mountRef} className="viewer-canvas" />
          {loading && <LoadingModel />}
          {!loading && meshErrors.length > 0 && (
            <div className="viewer-mesh-warning" role="alert">
              {meshErrors.length === 1
                ? "1 mesh is"
                : `${meshErrors.length} meshes are`}{" "}
              missing: {meshErrors.join(", ")}
            </div>
          )}
          <div className="viewer-tools" role="toolbar" aria-label="View">
            <button type="button" onClick={fitView}>
              <Focus aria-hidden /> Fit view
            </button>
            <button
              type="button"
              aria-pressed={showGrid}
              onClick={() => setShowGrid((on) => !on)}
            >
              <Grid3x3 aria-hidden /> Grid
            </button>
            <button
              type="button"
              aria-pressed={showCollision}
              title="Show the collision shapes of the URDF. This does not look for collisions."
              onClick={() => {
                setCollisionEnabled(true);
                setShowCollision((on) => !on);
              }}
            >
              <Box aria-hidden /> Collision shapes
            </button>
            {frames && frames.length > 0 && (
              <button
                type="button"
                aria-pressed={showFrames}
                title="Where each part is mounted, and where the next one goes: red, green, blue = x, y, z"
                onClick={() => setShowFrames((on) => !on)}
              >
                <Axis3d aria-hidden /> Frames
              </button>
            )}
            <button type="button" onClick={toggleFullscreen}>
              <Expand aria-hidden /> Fullscreen
            </button>
          </div>
        </>
      }
      panel={
        <>
          {children}
          <JointControls
            ranges={ranges}
            pose={pose}
            live={status}
            note={poseNote}
            onAnyway={() => setAnyway(pair)}
            onChange={(name, value) => show({ ...pose, [name]: value })}
            onHome={() => showWhole(homePose(ranges))}
            onRandomize={() => {
              if (!robotRef.current) return;
              const { pose: next, overlaps } = randomPose(robotRef.current, ranges);
              showWhole(next);
              setPoseNote(randomPoseNote(overlaps));
            }}
          />
        </>
      }
    />
  );
}
