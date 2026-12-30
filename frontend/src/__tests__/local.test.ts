import { describe, expect, it } from "vitest";
import { joinWithFrames, meshPartUrdf, readArm, type MeshPart, type Vec3 } from "../custom";
import { differences, semantics, type Semantics } from "../semantics";
import cases from "./localCases.json";

/**
 * Written by rdsa/test/test_local.py (#249): an arm package and a tool of one mesh that the MCP
 * service imported and joined on a catalog pedestal. The browser joins the same files and must
 * find the same robot: links, joints, frames, meshes, scales and inertias.
 */
const python = cases as unknown as {
  arm: { id: string; urdf: string; paths: string[]; flange: string; semantics: Semantics };
  tool: {
    id: string;
    mesh: string;
    scale: number;
    meshXyz: Vec3;
    meshRpy: Vec3;
    mountXyz: Vec3;
    mountRpy: Vec3;
    mass: number;
    size: Vec3;
    center: Vec3;
    semantics: Semantics;
  };
  base: { id: string; urdf: string; flange: string };
  placement: { arm: { yaw: number; offset: number[] } };
  name: string;
  semantics: Semantics;
};

function tool(): MeshPart {
  const { id, mesh, scale, meshXyz, meshRpy, mountXyz, mountRpy, mass, size, center } = python.tool;
  return {
    id,
    type: "end_effector",
    name: id,
    files: [],
    mesh,
    scale,
    meshXyz,
    meshRpy,
    mountXyz,
    mountRpy,
    mass,
    size,
    center,
  };
}

describe("parts of your own, as the MCP service imports them (#249)", () => {
  it("reads the arm alike, with its meshes at the same addresses", () => {
    const arm = readArm(python.arm.urdf, python.arm.id, python.arm.paths);
    expect(arm.missing).toEqual([]);
    expect(arm.flange).toBe(python.arm.flange);
    expect(differences(semantics(arm.urdf), python.arm.semantics)).toEqual([]);
  });

  it("writes the tool of one mesh alike, with its estimated inertia", () => {
    expect(differences(semantics(meshPartUrdf(tool())), python.tool.semantics)).toEqual([]);
  });

  it("joins them on the catalog pedestal into the same robot", () => {
    const arm = readArm(python.arm.urdf, python.arm.id, python.arm.paths);
    const { yaw, offset } = python.placement.arm;
    const { urdf } = joinWithFrames(
      [
        { id: python.base.id, urdf: python.base.urdf, flange: python.base.flange },
        { id: python.arm.id, urdf: arm.urdf, flange: python.arm.flange, yaw, offset },
        { id: python.tool.id, urdf: meshPartUrdf(tool()), flange: `${python.tool.id}_flange` },
      ],
      python.name,
    );
    expect(differences(semantics(urdf), python.semantics)).toEqual([]);
  });

  it("finds a tool point that is off by a millimetre", () => {
    const moved = { ...tool(), mountXyz: [0.031, 0.02, 0.12] as Vec3 };
    expect(differences(semantics(meshPartUrdf(moved)), python.tool.semantics)).not.toEqual([]);
  });
});
