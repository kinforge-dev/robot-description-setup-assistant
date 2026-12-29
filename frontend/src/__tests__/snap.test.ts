import { describe, expect, it } from "vitest";
import { addFrame, jointAxis, liftArm, linkMeshes, mountingSide, readArm } from "../custom";
import { snapArm } from "../customMesh";

/** A box as an ASCII STL file. */
function box([x0, y0, z0]: number[], [x1, y1, z1]: number[]): Blob {
  const v = [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0], [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]];
  const quads = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]];
  const facet = (a: number, b: number, c: number) =>
    ` facet normal 0 0 0\n  outer loop\n${[a, b, c].map((i) => `   vertex ${v[i].join(" ")}\n`).join("")}  endloop\n endfacet\n`;
  const text = quads.map(([a, b, c, d]) => facet(a, b, c) + facet(a, c, d)).join("");
  return new Blob([`solid b\n${text}endsolid b\n`]);
}

// The base_link reaches 0.05 below its origin; link_2 turns about x and reaches 0.3 along it.
const ARM = `<robot name="a">
  <link name="base_link"><visual><geometry><mesh filename="meshes/base.stl"/></geometry></visual></link>
  <joint name="j1" type="revolute"><parent link="base_link"/><child link="link_1"/><origin xyz="0 0 0.1"/>
    <axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint>
  <link name="link_1"/>
  <joint name="j2" type="revolute"><parent link="link_1"/><child link="link_2"/>
    <axis xyz="1 0 0"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint>
  <link name="link_2"><visual><origin xyz="0.1 0 0" rpy="0 0 0"/><geometry><mesh filename="meshes/end.stl" scale="0.001 0.001 0.001"/></geometry></visual></link>
</robot>`;

describe("snapping", () => {
  it("mounts a part by the side nearest its origin, or by its bottom", () => {
    expect(mountingSide([-1, 0, -1], [1, 2, 1])).toBe("-y");
    expect(mountingSide([-1, -1, -3], [1, 1, 0])).toBe("+z");
    expect(mountingSide([-1, -1, -1], [1, 1, 1])).toBe("-z"); // the origin in the middle
  });

  it("reads the meshes and the joint axis of a link", () => {
    expect(linkMeshes(ARM, "link_2")).toEqual([
      { file: "meshes/end.stl", xyz: [0.1, 0, 0], rpy: [0, 0, 0], scale: [0.001, 0.001, 0.001] },
    ]);
    expect(jointAxis(ARM, "link_2")).toEqual([1, 0, 0]);
    expect(jointAxis(ARM, "base_link")).toEqual([0, 0, 1]);
  });

  it("puts the flange on the end face of the last link, and the arm on its lowest point", async () => {
    const arm = readArm(ARM, "arm", ["meshes/base.stl", "meshes/end.stl"]);
    const files = new Map([
      ["meshes/base.stl", box([-0.05, -0.05, -0.05], [0.05, 0.05, 0.1])],
      ["meshes/end.stl", box([-20, -20, -20], [200, 20, 20])], // in mm, 0.1 m out
    ]);
    const snap = await snapArm(arm.urdf, arm.flange, arm.root, "arm", files);
    expect(arm.flange).toBe("link_2");
    expect(snap.end).toBe(true);
    expect(snap.flangeXyz[0]).toBeCloseTo(0.3);
    expect(snap.flangeXyz[1]).toBeCloseTo(0);
    expect(snap.flangeRpy[1]).toBeCloseTo(Math.PI / 2); // z out along x
    expect(snap.lift).toBeCloseTo(0.05);

    let urdf = liftArm(arm.urdf, "arm", snap.lift);
    expect(urdf).toMatch(/<joint name="arm_mount"[^]*?xyz="0 0 0.05"/);
    urdf = addFrame(urdf, "link_2", "arm_flange", snap.flangeXyz, snap.flangeRpy);
    expect(readArm(urdf.replace(/package:\/\/rdsa_custom\/arm\//g, ""), "x", []).links).toContain(
      "arm_flange",
    );
  });
});
