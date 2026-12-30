import { describe, expect, it } from "vitest";
import { joinsHere } from "../customAssembly";
import { linkBox, meshBox, readMesh } from "../customMesh";

/** A COLLADA file with one triangle from 0 to 100 along x and y, in millimetres. */
const DAE = `<?xml version="1.0" encoding="utf-8"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
  <asset><unit name="millimeter" meter="0.001"/><up_axis>Y_UP</up_axis></asset>
  <library_geometries>
    <geometry id="tri"><mesh>
      <source id="tri-pos"><float_array id="tri-arr" count="9">0 0 0 100 0 0 0 100 0</float_array>
        <technique_common><accessor source="#tri-arr" count="3" stride="3">
          <param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/>
        </accessor></technique_common></source>
      <vertices id="tri-vtx"><input semantic="POSITION" source="#tri-pos"/></vertices>
      <triangles count="1"><input semantic="VERTEX" source="#tri-vtx" offset="0"/><p>0 1 2</p></triangles>
    </mesh></geometry>
  </library_geometries>
  <library_visual_scenes>
    <visual_scene id="scene"><node id="n"><instance_geometry url="#tri"/></node></visual_scene>
  </library_visual_scenes>
  <scene><instance_visual_scene url="#scene"/></scene>
</COLLADA>`;

describe("the unit of a COLLADA file", () => {
  it("counts in the box of a mesh, as in the 3D view", async () => {
    const mesh = await readMesh("part.dae", new Blob([DAE]));
    expect(meshBox(mesh, 1, [0, 0, 0]).max.x).toBeCloseTo(0.1); // 100 mm
    expect(meshBox(mesh, 2, [0, 0, 0]).max.x).toBeCloseTo(0.2);
    // Measured again: the scale of one measure does not stay on the mesh.
    expect(meshBox(mesh, 1, [0, 0, 0]).max.x).toBeCloseTo(0.1);
  });

  it("counts in the box of a link", async () => {
    const urdf = `<robot name="a"><link name="l"><visual><origin xyz="0 0 0.5"/>
      <geometry><mesh filename="part.dae" scale="2 2 2"/></geometry></visual></link></robot>`;
    const box = await linkBox(urdf, "l", "a", new Map([["part.dae", new Blob([DAE])]]));
    expect(box!.max.x).toBeCloseTo(0.2);
    expect(box!.min.z).toBeCloseTo(0.5);
  });
});

describe("who joins a turned assembly", () => {
  const parts = {
    arm: { id: "ur3", display_name: "UR3" },
    end_effector: { id: "g", display_name: "G" },
  } as unknown as Parameters<typeof joinsHere>[0];

  it("is the app or the website for catalog parts, so that the package keeps its xacro", () => {
    expect(joinsHere(parts)).toBe(false);
  });

  it("is the browser for parts of the user's own", () => {
    const own = { ...parts, end_effector: { ...parts.end_effector!, custom: true } };
    expect(joinsHere(own)).toBe(true);
  });
});

describe("the key of a mesh of your own", () => {
  it("is the file name, also with a lone % in it (#176)", async () => {
    const { customKey } = await import("../customMesh");
    expect(customKey("/meshes/rdsa_custom/p1/a%20b.stl", "/meshes")).toBe("p1/a b.stl");
    expect(customKey("/meshes/rdsa_custom/p1/50%.stl", "/meshes/")).toBe("p1/50%.stl");
    expect(customKey("/meshes/other/x.stl", "/meshes")).toBeNull();
  });
});
