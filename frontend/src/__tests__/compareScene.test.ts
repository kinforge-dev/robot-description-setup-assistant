import * as THREE from "three";
import type { URDFRobot } from "urdf-loader";
import { describe, expect, it } from "vitest";
import afterText from "../compareExample/after.urdf?raw";
import beforeText from "../compareExample/before.urdf?raw";
import {
  boxAround,
  highlight,
  inRoot,
  linkOf,
  linksUnder,
  LoadError,
  loadRevision,
  objectOf,
  offsetArrow,
  release,
  setJoints,
  showGeometry,
  styleRevision,
  triad,
  triadAt,
} from "../compareScene";

const STL = new TextEncoder().encode("solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid t\n");
const withMesh = (file: string) =>
  `<robot name="m"><link name="a"><visual><geometry><mesh filename="${file}"/></geometry></visual></link></robot>`;

/** The visual and collision elements under a link that are shown. */
function shown(robot: THREE.Object3D, link: string): string[] {
  const out: string[] = [];
  robot.traverse((o) => {
    const kind = (o as { isURDFVisual?: boolean }).isURDFVisual ? "visual" : (o as { isURDFCollider?: boolean }).isURDFCollider ? "collision" : null;
    if (kind && o.parent?.name === link && o.visible) out.push(kind);
  });
  return out.sort();
}

describe("loading a revision", () => {
  it("reads links, joints, and visual and collision geometry", async () => {
    const { robot, missing } = await loadRevision(beforeText, new Map());
    expect(missing).toEqual([]);
    expect(Object.keys(robot.links)).toContain("palm");
    expect(Object.keys(robot.joints)).toContain("palm_joint");
    expect(shown(robot, "palm")).toEqual(["collision", "visual"]);
    const after = await loadRevision(afterText, new Map());
    expect(shown(after.robot, "palm")).toEqual(["visual"]);
  });

  it("draws a mesh only from the files given, and lists the rest", async () => {
    const none = await loadRevision(withMesh("package://arm/meshes/a.stl"), new Map());
    expect(none.missing).toEqual(["package://arm/meshes/a.stl"]);
    const given = await loadRevision(withMesh("package://arm/meshes/a.stl"), new Map([["a.stl", STL]]));
    expect(given.missing).toEqual([]);
    let meshes = 0;
    given.robot.traverse((o) => (meshes += (o as THREE.Mesh).isMesh ? 1 : 0));
    expect(meshes).toBe(1);
    const unknown = await loadRevision(withMesh("a.dae"), new Map([["a.dae", STL]]));
    expect(unknown.missing).toEqual(["a.dae"]);
  });

  it("refuses text that is not URDF", async () => {
    await expect(loadRevision("<robot", new Map())).rejects.toBeInstanceOf(LoadError);
    await expect(loadRevision("<sdf/>", new Map())).rejects.toThrow(/not URDF/);
    await expect(loadRevision("<robot name='x'></robot>", new Map())).rejects.toThrow(/no link/);
  });

  it("can be cancelled, before or while meshes come", async () => {
    const early = new AbortController();
    early.abort();
    await expect(loadRevision(beforeText, new Map(), early.signal)).rejects.toMatchObject({ name: "AbortError" });
    const late = new AbortController();
    const pending = loadRevision(withMesh("a.stl"), new Map([["a.stl", STL]]), late.signal);
    late.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  });
});

describe("drawing two revisions", () => {
  it("draws the baseline as a see-through wireframe and the candidate solid", async () => {
    const before = (await loadRevision(beforeText, new Map())).robot;
    const after = (await loadRevision(afterText, new Map())).robot;
    styleRevision(before, "before");
    styleRevision(after, "after");
    const material = (robot: URDFRobot) => {
      let m: THREE.Material | null = null;
      robot.links.link_2.traverse((o) => {
        if ((o as THREE.Mesh).isMesh && !m) m = (o as THREE.Mesh).material as THREE.Material;
      });
      return m as unknown as THREE.MeshBasicMaterial & THREE.MeshStandardMaterial;
    };
    expect(material(before).wireframe).toBe(true);
    expect(material(before).transparent).toBe(true);
    expect(material(after).wireframe).toBe(false);
    highlight(after, new Set(["link_2"]));
    expect(material(after).emissive.getHex()).not.toBe(0);
    highlight(before, new Set(["link_2"]));
    expect(material(before).opacity).toBeGreaterThan(0.9);
    highlight(after, new Set());
    expect(material(after).emissive.getHex()).toBe(0);
  });

  it("shows a removed collision box with the visual geometry hidden", async () => {
    const before = (await loadRevision(beforeText, new Map())).robot;
    showGeometry(before, { visual: false, collision: true });
    expect(shown(before, "palm")).toEqual(["collision"]);
    showGeometry(before, { visual: true, collision: true, only: new Set(["palm"]) });
    expect(shown(before, "link_2")).toEqual([]);
    expect(shown(before, "palm")).toEqual(["collision", "visual"]);
    showGeometry(before, { visual: true, collision: false, hide: new Set(["palm"]) });
    expect(shown(before, "palm")).toEqual([]);
    expect(shown(before, "link_2")).toEqual(["visual"]);
  });

  it("puts both at the same joint values, the 15 mm spacer where the diff says", async () => {
    const before = (await loadRevision(beforeText, new Map())).robot;
    const after = (await loadRevision(afterText, new Map())).robot;
    const q = { joint_2: 1.2, joint_3: -0.6, finger_left_joint: 0.02 };
    setJoints(before, q);
    setJoints(after, q);
    const tcp = (r: typeof before) => new THREE.Vector3().setFromMatrixPosition(inRoot(r, objectOf(r, "tcp")!));
    expect(tcp(after).distanceTo(tcp(before))).toBeCloseTo(0.015, 9);
    expect(tcp(before).x).toBeCloseTo(0.9007942474977902, 9);
    expect(tcp(before).z).toBeCloseTo(1.2166873007187893, 9);
    // The mimic finger follows its lead.
    expect(after.joints.finger_right_joint.jointValue[0]).toBeCloseTo(0.02, 9);
    setJoints(after, {});
    expect(after.joints.joint_2.jointValue[0]).toBe(0);
  });

  it("finds the link a change is about, and what moves with a joint", async () => {
    const robot = (await loadRevision(beforeText, new Map())).robot;
    expect(linkOf(robot, "joint", "palm_joint")).toBe("palm");
    expect(linkOf(robot, "geometry", "palm")).toBe("palm");
    expect(linkOf(robot, "joint", "nope")).toBeNull();
    expect(linkOf(robot, "link", "nope")).toBeNull();
    expect([...linksUnder(robot, "palm")].sort()).toEqual(["finger_left", "finger_right", "palm", "tcp"]);
    expect(objectOf(robot, "nope")).toBeNull();
    release(robot);
  });
});

describe("marks", () => {
  it("dashes the baseline's triads", () => {
    const lines = (g: THREE.Group) => g.children.map((c) => ((c as THREE.Line).material as THREE.Material).type);
    expect(lines(triad(0.1, "before"))).toEqual(Array(3).fill("LineDashedMaterial"));
    expect(lines(triad(0.1, "after"))).toEqual(Array(3).fill("LineBasicMaterial"));
    const t = triadAt([1, 2, 3], [0, 0, 1, 0], 0.1, "after");
    expect(t.position.toArray()).toEqual([1, 2, 3]);
    expect(t.quaternion.z).toBe(1);
  });

  it("draws an arrow from where a frame was to where it is, none if it did not move", () => {
    const arrow = offsetArrow([0, 0, 1.67], [0, 0, 1.685], 0.1)!;
    expect(arrow.position.z).toBeCloseTo(1.67);
    expect(offsetArrow([1, 1, 1], [1, 1, 1], 0.1)).toBeNull();
  });

  it("frames a small change with room around it", () => {
    const box = boxAround([new THREE.Vector3(0, 0, 0), new THREE.Vector3(0, 0, 0.015)], 0.3);
    const size = box.getSize(new THREE.Vector3());
    expect(size.x).toBeCloseTo(0.3);
    expect(size.z).toBeCloseTo(0.3);
    expect(boxAround([], 1).isEmpty()).toBe(true);
  });
});
