/**
 * The 3D view of a recorded path (#330): the arm as a skeleton of its joints, the predicted and
 * the observed path of the tool, and each residual as a vector from predicted to observed,
 * drawn larger by a chosen factor. Meshes are never loaded: the joints say where the links are,
 * and a recording comes with no meshes. Everything is in the model's base, z up.
 */
import * as THREE from "three";
import URDFLoader, { type URDFRobot } from "urdf-loader";
import type { Sample, Track, Vec3 } from "./trackModel";

export class ArmError extends Error {}

export const COLORS = {
  predicted: 0x2f7dd1,
  observed: 0xe08a1e,
  outlier: 0xd23c3c,
  arm: 0x8892a0,
  selected: 0x18a058,
};

/** The arm of a URDF text, without meshes. */
export function loadArm(text: string): URDFRobot {
  if (!/<robot[\s>]/.test(text)) throw new ArmError("This file is not a URDF: it has no <robot>.");
  const loader = new URDFLoader();
  loader.parseVisual = false;
  loader.parseCollision = false;
  loader.loadMeshCb = (_path, _manager, _material, done) => done(new THREE.Object3D());
  const robot = loader.parse(text);
  if (!robot || Object.keys(robot.links ?? {}).length === 0)
    throw new ArmError("This URDF has no links.");
  return robot;
}

/** Joint positions of one sample, by the result's joint names. */
export function pose(robot: URDFRobot, track: Pick<Track, "joints">, sample: Sample) {
  track.joints.forEach((name, i) => {
    if (robot.joints[name]) robot.setJointValue(name, sample.q[i]);
  });
  robot.updateMatrixWorld(true);
}

const v3 = (v: Vec3) => new THREE.Vector3(v[0], v[1], v[2]);

function line(points: THREE.Vector3[], color: number, dashed = false): THREE.Line {
  const geometry = new THREE.BufferGeometry().setFromPoints(points);
  const material = dashed
    ? new THREE.LineDashedMaterial({ color, dashSize: 0.01, gapSize: 0.006 })
    : new THREE.LineBasicMaterial({ color });
  const out = new THREE.Line(geometry, material);
  if (dashed) out.computeLineDistances();
  return out;
}

/** One line for each run of samples of the same set, so that two recordings are not joined. */
export function runs(samples: Sample[]): Sample[][] {
  const out: Sample[][] = [];
  for (const s of samples) {
    const last = out[out.length - 1];
    if (last && last[last.length - 1].set === s.set) last.push(s);
    else out.push([s]);
  }
  return out;
}

/** The end of a residual vector drawn `scale` times as long. */
export function vectorEnd(sample: Sample, scale: number): Vec3 {
  const p = sample.predicted.xyz;
  const r = sample.residual;
  return [p[0] + r[0] * scale, p[1] + r[1] * scale, p[2] + r[2] * scale];
}

export interface TrackScene {
  root: THREE.Group;
  /** Redraw the vectors at this scale, and mark this sample. */
  update: (selected: Sample | null, scale: number) => void;
  /** The box of the paths and the arm, in the stage's frame. */
  box: () => THREE.Box3;
  dispose: () => void;
}

export function buildScene(track: Track, robot: URDFRobot | null): TrackScene {
  const root = new THREE.Group();
  root.name = "recorded path";
  root.rotation.x = -Math.PI / 2; // z up, as in the URDF
  const owned: { geometry: THREE.BufferGeometry; material: THREE.Material }[] = [];
  const keep = <T extends THREE.Line | THREE.Mesh | THREE.LineSegments>(o: T) => {
    owned.push({ geometry: o.geometry, material: o.material as THREE.Material });
    return o;
  };

  for (const run of runs(track.samples)) {
    const dashed = run[0].set === "holdout";
    const predicted = keep(line(run.map((s) => v3(s.predicted.xyz)), COLORS.predicted, dashed));
    predicted.name = `predicted ${run[0].set}`;
    const observed = keep(line(run.map((s) => v3(s.observed.xyz)), COLORS.observed, dashed));
    observed.name = `observed ${run[0].set}`;
    root.add(predicted, observed);
  }

  const vectors = new THREE.BufferGeometry();
  const vectorMaterial = new THREE.LineBasicMaterial({ vertexColors: true });
  const arrows = new THREE.LineSegments(vectors, vectorMaterial);
  arrows.name = "residuals";
  owned.push({ geometry: vectors, material: vectorMaterial });
  root.add(arrows);

  const arm = new THREE.Group();
  arm.name = "arm";
  root.add(arm);
  if (robot) {
    robot.visible = false; // the skeleton shows it; the robot only holds the joints
    root.add(robot);
  }
  const bone = new THREE.LineBasicMaterial({ color: COLORS.arm });
  const knuckleGeometry = new THREE.SphereGeometry(1, 12, 8);
  const knuckle = new THREE.MeshStandardMaterial({ color: COLORS.arm, roughness: 0.6 });
  owned.push({ geometry: knuckleGeometry, material: bone }, { geometry: knuckleGeometry, material: knuckle });

  const dot = (color: number, name: string) => {
    const material = new THREE.MeshStandardMaterial({ color, roughness: 0.4 });
    const mesh = new THREE.Mesh(knuckleGeometry, material);
    owned.push({ geometry: knuckleGeometry, material });
    mesh.name = name;
    mesh.visible = false;
    root.add(mesh);
    return mesh;
  };
  const atPredicted = dot(COLORS.predicted, "selected predicted");
  const atObserved = dot(COLORS.observed, "selected observed");
  const selectedVector = keep(line([new THREE.Vector3(), new THREE.Vector3()], COLORS.selected));
  selectedVector.name = "selected residual";
  selectedVector.visible = false;
  root.add(selectedVector);

  const size = () => {
    const box = new THREE.Box3();
    for (const s of track.samples) box.expandByPoint(v3(s.predicted.xyz));
    return Math.max(box.getSize(new THREE.Vector3()).length(), 0.2);
  };
  const extent = size();

  const drawArm = () => {
    for (const child of [...arm.children]) {
      arm.remove(child);
      if (child instanceof THREE.Line) child.geometry.dispose();
    }
    if (!robot) return;
    root.updateMatrixWorld(true);
    const inverse = root.matrixWorld.clone().invert();
    const at = (o: THREE.Object3D) => o.getWorldPosition(new THREE.Vector3()).applyMatrix4(inverse);
    const points: THREE.Vector3[] = [];
    for (const joint of Object.values(robot.joints)) {
      const parent = joint.parent;
      if (!parent) continue;
      points.push(at(parent), at(joint));
      const ball = new THREE.Mesh(knuckleGeometry, knuckle);
      ball.scale.setScalar(extent * 0.012);
      ball.position.copy(at(joint));
      arm.add(ball);
    }
    const bones = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(points), bone);
    bones.name = "bones";
    arm.add(bones);
  };

  const update = (selected: Sample | null, scale: number) => {
    const positions: number[] = [];
    const colors: number[] = [];
    const color = new THREE.Color();
    for (const s of track.samples) {
      positions.push(...s.predicted.xyz, ...vectorEnd(s, scale));
      color.setHex(s.outlier ? COLORS.outlier : COLORS.observed);
      colors.push(color.r, color.g, color.b, color.r, color.g, color.b);
    }
    vectors.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
    vectors.setAttribute("color", new THREE.Float32BufferAttribute(colors, 3));
    vectors.computeBoundingSphere();
    for (const mesh of [atPredicted, atObserved]) mesh.scale.setScalar(extent * 0.008);
    if (selected) {
      if (robot) pose(robot, track, selected);
      atPredicted.position.copy(v3(selected.predicted.xyz));
      atObserved.position.copy(v3(selected.observed.xyz));
      selectedVector.geometry.setFromPoints([
        v3(selected.predicted.xyz),
        v3(vectorEnd(selected, scale)),
      ]);
    }
    atPredicted.visible = atObserved.visible = selectedVector.visible = !!selected;
    drawArm();
  };

  const box = () => {
    root.updateMatrixWorld(true);
    const out = new THREE.Box3();
    for (const s of track.samples) out.expandByPoint(v3(s.predicted.xyz).applyMatrix4(root.matrixWorld));
    arm.updateMatrixWorld(true);
    out.union(new THREE.Box3().setFromObject(arm));
    return out;
  };

  const dispose = () => {
    for (const child of [...arm.children])
      if (child instanceof THREE.LineSegments) child.geometry.dispose();
    for (const { geometry, material } of owned) {
      geometry.dispose();
      material.dispose();
    }
    root.removeFromParent();
  };

  return { root, update, box, dispose };
}
