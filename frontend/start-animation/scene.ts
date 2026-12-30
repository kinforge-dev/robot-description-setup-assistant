/**
 * The scene of the start screen animation: four robots that stand up straight and then
 * bend into the letters R, D, S and A, while the letters are drawn behind them.
 * render.py draws it frame by frame with window.drawFrame.
 */
import * as THREE from "three";
import URDFLoader, { type URDFRobot } from "urdf-loader";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";
import { prepareMaterials, LINEAR_COLORS } from "../src/materials";
import { getGltfLoader, loadManifest, optGlbUrl } from "../src/meshOpt";
import { resolvePackageUrl } from "../src/meshUrl";
import { SCENE, framePose, letterProgress, type Part } from "./timeline";

declare global {
  interface Window {
    ready: Promise<void>;
    /** Draw the robots, the letters or both. */
    drawFrame: (seconds: number, layer?: "robots" | "letters") => void;
    /** For tuning: show these poses, by robot index. */
    showPoses: (poses: Record<string, number>[]) => void;
  }
}

const view = document.getElementById("view")!;
const width = view.clientWidth;
const height = view.clientHeight;

const renderer = new THREE.WebGLRenderer({
  antialias: true,
  alpha: true,
  preserveDrawingBuffer: true,
});
renderer.setPixelRatio(1);
renderer.setSize(width, height);
renderer.toneMapping = THREE.NeutralToneMapping;
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;

// The letters are behind the robots: an SVG under the canvas.
const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
svg.setAttribute("width", String(width));
svg.setAttribute("height", String(height));
svg.style.position = "absolute";
svg.style.inset = "0";
view.style.position = "relative";
renderer.domElement.style.position = "absolute";
renderer.domElement.style.inset = "0";
view.append(svg, renderer.domElement);

const scene = new THREE.Scene();
const pmrem = new THREE.PMREMGenerator(renderer);
scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
scene.environmentIntensity = 0.5;

const camera = new THREE.PerspectiveCamera(SCENE.camera.fov, width / height, 0.05, 50);
camera.position.fromArray(SCENE.camera.position);
camera.lookAt(new THREE.Vector3().fromArray(SCENE.camera.target));
camera.updateMatrixWorld();

const sun = new THREE.DirectionalLight(0xffffff, 1.4);
sun.position.set(1.2, 4.2, 2.6);
sun.target.position.set(0, 0, 0);
sun.castShadow = true;
sun.shadow.mapSize.set(4096, 4096);
sun.shadow.normalBias = 0.01;
Object.assign(sun.shadow.camera, { left: -3, right: 3, top: 3, bottom: -3, near: 0.1, far: 12 });
scene.add(sun, sun.target);

const floor = new THREE.Mesh(
  new THREE.PlaneGeometry(12, 12),
  new THREE.ShadowMaterial({ opacity: 0.2, depthWrite: false }),
);
floor.rotation.x = -Math.PI / 2;
floor.receiveShadow = true;
scene.add(floor);

function loadRobot(part: Part): Promise<URDFRobot> {
  return new Promise((resolve, reject) => {
    let pending = 0;
    let parsed = false;
    let robot: URDFRobot | null = null;
    const settle = () => {
      if (parsed && pending === 0 && robot) resolve(robot);
    };
    const loader = new URDFLoader();
    loader.packages = (pkg: string) => resolvePackageUrl("/meshes", `package://${pkg}`);
    loader.parseCollision = false;
    const loadSource = loader.loadMeshCb;
    loader.loadMeshCb = (path, manager, material, done) => {
      pending += 1;
      const finish = (mesh: THREE.Object3D, err?: Error) => {
        if (err) return reject(err);
        done(mesh, err);
        pending -= 1;
        settle();
      };
      void loadManifest().then(() => {
        const glb = optGlbUrl(path);
        if (!glb) {
          return loadSource.call(loader, path, manager, material, (mesh, err) => {
            if (/\.dae$/i.test(path)) mesh?.traverse((o) => (o.userData[LINEAR_COLORS] = true));
            finish(mesh, err);
          });
        }
        getGltfLoader().load(
          glb,
          (gltf) => {
            if (/\.stl$/i.test(path)) {
              gltf.scene.traverse((o) => {
                if ((o as THREE.Mesh).isMesh) (o as THREE.Mesh).material = material;
              });
            }
            finish(gltf.scene);
          },
          undefined,
          (err) => reject(err as Error),
        );
      });
    };
    fetch(`/data/models/${part.model}.urdf`)
      .then((r) => r.text())
      .then((xml) => {
        robot = loader.parse(xml);
        parsed = true;
        settle();
      }, reject);
  });
}

const robots: URDFRobot[] = [];

function paint(robot: URDFRobot, links: Record<string, string>) {
  for (const [link, color] of Object.entries(links)) {
    // Only the link's own meshes, not those of the links that hang on it.
    const visit = (object: THREE.Object3D) => {
      const mesh = object as THREE.Mesh;
      if (mesh.isMesh) {
        const material = (mesh.material as THREE.MeshStandardMaterial).clone();
        material.color.set(color);
        mesh.material = material;
      }
      for (const child of object.children) {
        if (!(child as THREE.Object3D & { isURDFLink?: boolean }).isURDFLink) visit(child);
      }
    };
    if (robot.links[link]) visit(robot.links[link]);
  }
}

function setPose(robot: URDFRobot, pose: Record<string, number>) {
  for (const [name, value] of Object.entries(pose)) robot.setJointValue(name, value);
}

window.ready = (async () => {
  for (const part of SCENE.parts) {
    const robot = await loadRobot(part);
    const group = new THREE.Group();
    group.rotation.x = -Math.PI / 2; // URDF is z up
    const place = new THREE.Group();
    place.position.set(part.at[0], part.at[1], 0);
    place.rotation.z = part.yaw;
    place.add(robot);
    group.add(place);
    scene.add(group);
    prepareMaterials(robot);
    if (part.paint) paint(robot, part.paint);
    robots.push(robot);
  }
  // Each letter stands behind its robot in the letter pose, a bit larger than the robot.
  SCENE.parts.forEach((part, i) => {
    setPose(robots[i], { ...part.neutral, ...part.pose });
    robots[i].updateMatrixWorld(true);
    const [left, top, right, bottom] = screenBox(robots[i].links.mount_point);
    const size = (bottom - top) * SCENE.letterSize;
    const [, , w] = part.letter.box;
    const x = (left + right) / 2 - (w * size) / 2 + part.letter.box[0] * size;
    const y = (top + bottom) / 2 - size / 2 + part.letter.box[1] * size;
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", part.letter.path);
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", SCENE.letterColor);
    path.setAttribute("stroke-width", String(SCENE.letterWidth / size));
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("stroke-linejoin", "round");
    path.setAttribute("transform", `translate(${x} ${y}) scale(${size})`);
    svg.append(path);
    const length = path.getTotalLength();
    path.setAttribute("stroke-dasharray", `${length} ${length}`);
  });
})();

/** Where an object is in the picture: left, top, right and bottom in pixels. */
function screenBox(object: THREE.Object3D): number[] {
  scene.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(object, true);
  const xs: number[] = [];
  const ys: number[] = [];
  for (let i = 0; i < 8; i++) {
    const p = new THREE.Vector3(
      i & 1 ? box.max.x : box.min.x,
      i & 2 ? box.max.y : box.min.y,
      i & 4 ? box.max.z : box.min.z,
    ).project(camera);
    xs.push(((p.x + 1) / 2) * width);
    ys.push(((1 - p.y) / 2) * height);
  }
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}

window.drawFrame = (seconds, layer) => {
  svg.style.visibility = layer === "robots" ? "hidden" : "visible";
  renderer.domElement.style.visibility = layer === "letters" ? "hidden" : "visible";
  SCENE.parts.forEach((part, i) => {
    setPose(robots[i], framePose(part, i, seconds));
    const path = svg.children[i] as SVGPathElement;
    path.setAttribute(
      "stroke-dashoffset",
      String(path.getTotalLength() * (1 - letterProgress(i, seconds))),
    );
  });
  scene.updateMatrixWorld(true);
  renderer.render(scene, camera);
};

window.showPoses = (poses) => {
  poses.forEach((pose, i) => setPose(robots[i], { ...SCENE.parts[i].neutral, ...pose }));
  for (const path of Array.from(svg.children)) path.setAttribute("stroke-dashoffset", "0");
  renderer.render(scene, camera);
};
