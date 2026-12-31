import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";
import { frameLoop } from "./frameLoop";

/** The floor: a grid with lines every meter and finer ones between, which fades out. */
function createGrid(): THREE.Mesh<THREE.PlaneGeometry, THREE.ShaderMaterial> {
  const material = new THREE.ShaderMaterial({
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    uniforms: { radius: { value: 2 } },
    vertexShader: `
      varying vec2 at;
      void main() {
        vec4 world = modelMatrix * vec4(position, 1.0);
        at = world.xz;
        gl_Position = projectionMatrix * viewMatrix * world;
      }`,
    fragmentShader: `
      uniform float radius;
      varying vec2 at;
      float lines(float cell) {
        vec2 p = at / cell;
        vec2 d = abs(fract(p - 0.5) - 0.5) / fwidth(p);
        return 1.0 - min(min(d.x, d.y), 1.0);
      }
      void main() {
        float line = max(lines(0.25) * 0.35, lines(1.0));
        float fade = 1.0 - smoothstep(0.3, 1.0, length(at) / radius);
        gl_FragColor = vec4(vec3(0.5), line * fade * 0.45);
      }`,
  });
  const grid = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), material);
  grid.rotation.x = -Math.PI / 2;
  return grid;
}

export interface Stage {
  scene: THREE.Scene;
  /** Draw again. Nothing is drawn while nothing changes. */
  redraw: () => void;
  /** Place the camera, floor and light so that the box fills the view. */
  /** Show the whole box, from the front corner or from where the camera is now. */
  fit: (box: THREE.Box3, keepAngle?: boolean) => void;
  showGrid: (on: boolean) => void;
  dispose: () => void;
  /** For picking what is under the pointer (#301). */
  camera?: THREE.Camera;
  canvas?: HTMLCanvasElement;
  /** The camera's orbit, switched off while a 3D handle is dragged (#302). */
  orbit?: { enabled: boolean };
}

/** Camera, light and floor for one 3D view. The background is that of the page. */
export function createStage(mount: HTMLElement): Stage {
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(35, 1, 0.01, 100);

  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  // Made for showing products: unlike ACES it keeps the colors as they are.
  renderer.toneMapping = THREE.NeutralToneMapping;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  mount.appendChild(renderer.domElement);

  const pmrem = new THREE.PMREMGenerator(renderer);
  const environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  scene.environment = environment;
  scene.environmentIntensity = 0.5;

  const sun = new THREE.DirectionalLight(0xffffff, 1.4);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.normalBias = 0.01;
  scene.add(sun, sun.target);

  const grid = createGrid();
  const shadow = new THREE.Mesh(
    new THREE.PlaneGeometry(1, 1),
    new THREE.ShadowMaterial({ opacity: 0.2, depthWrite: false }),
  );
  shadow.rotation.x = -Math.PI / 2;
  shadow.receiveShadow = true;
  scene.add(grid, shadow);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.1;

  // Frames are drawn only while something changes or the camera still glides (#200).
  let dirty = true;
  const loop = frameLoop(() => {
    const gliding = controls.update();
    if (dirty) {
      dirty = false;
      renderer.render(scene, camera);
    }
    return gliding;
  });
  const redraw = () => {
    dirty = true;
    loop.wake();
  };
  controls.addEventListener("change", redraw);
  controls.addEventListener("start", redraw);

  const resize = () => {
    const width = mount.clientWidth || 600;
    const height = mount.clientHeight || 400;
    renderer.setSize(width, height);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    redraw();
  };
  resize();
  const observer = new ResizeObserver(resize);
  observer.observe(mount);

  const fit = (box: THREE.Box3, keepAngle = false) => {
    if (box.isEmpty()) return;
    const { center, radius } = box.getBoundingSphere(new THREE.Sphere());
    const half = THREE.MathUtils.degToRad(camera.fov / 2);
    const narrow = Math.min(half, Math.atan(Math.tan(half) * camera.aspect));
    const distance = radius / Math.sin(narrow);
    if (keepAngle) camera.position.sub(controls.target);
    else camera.position.set(1, 0.5, 1);
    camera.position
      .normalize()
      .multiplyScalar(distance)
      .add(center);
    camera.near = distance / 100;
    camera.far = distance * 20;
    camera.updateProjectionMatrix();
    controls.target.copy(center);
    controls.minDistance = radius * 0.2;
    controls.maxDistance = distance * 5;
    controls.update();

    const floor = Math.min(0, box.min.y);
    const size = Math.max(radius * 4, 1.5);
    shadow.position.set(center.x, floor - radius * 0.001, center.z);
    shadow.scale.setScalar(size * 2);
    grid.position.y = floor - radius * 0.002;
    grid.scale.setScalar(size * 2);
    grid.material.uniforms.radius.value = size;

    sun.position.set(0.6, 1.6, 0.9).multiplyScalar(radius * 2).add(center);
    sun.target.position.copy(center);
    // Twice the size, so that the shadow stays whole when the joints move.
    const view = sun.shadow.camera;
    view.left = view.bottom = -radius * 2;
    view.right = view.top = radius * 2;
    view.near = 0.01;
    view.far = radius * 8;
    view.updateProjectionMatrix();
    redraw();
  };

  loop.wake();

  const showGrid = (on: boolean) => {
    grid.visible = on;
    redraw();
  };

  const dispose = () => {
    loop.stop();
    observer.disconnect();
    controls.dispose();
    for (const plane of [grid, shadow]) {
      plane.geometry.dispose();
      plane.material.dispose();
    }
    sun.dispose();
    environment.dispose();
    pmrem.dispose();
    renderer.dispose();
    renderer.forceContextLoss();
    renderer.domElement.remove();
  };

  return { scene, redraw, fit, showGrid, dispose, camera, canvas: renderer.domElement, orbit: controls };
}
