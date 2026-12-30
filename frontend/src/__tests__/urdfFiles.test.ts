import { describe, expect, it, vi } from "vitest";
import { files as customFiles } from "../meshFiles";
import { urdfWithMeshes } from "../urdfFiles";
import portableCases from "./portableCases.json";

const URDF = `<robot name="ur3_hand">
  <link name="a"><visual><geometry><mesh filename="package://ur_description/meshes/ur3/visual/base.dae"/></geometry></visual>
  <collision><geometry><mesh filename="package://ur_description/meshes/ur3/collision/base.stl" scale="1 1 1"/></geometry></collision></link>
  <link name="b"><visual><geometry><mesh filename="package://rdsa_custom/custom_hand_0001/hand.stl"/></geometry></visual></link>
  <link name="c"><visual><geometry><mesh filename="package://ur_description/meshes/ur3/visual/base.dae"/></geometry></visual></link>
</robot>`;

const DAE = `<COLLADA><library_images><image id="i"><init_from>textures/steel.png</init_from></image></library_images></COLLADA>`;

describe("a URDF with its meshes (#216)", () => {
  it("has every mesh once, its textures, and paths relative to the URDF", async () => {
    customFiles.set("custom_hand_0001/hand.stl", new Blob(["solid hand"]));
    const answers: Record<string, string> = {
      "/meshes/ur_description/meshes/ur3/visual/base.dae": DAE,
      "/meshes/ur_description/meshes/ur3/collision/base.stl": "solid base",
      "/meshes/ur_description/meshes/ur3/visual/textures/steel.png": "PNG",
    };
    const fetchImpl = vi.fn(async (url: string) =>
      url in answers
        ? new Response(answers[url])
        : new Response("", { status: 404 }),
    ) as unknown as typeof fetch;
    const files = await urdfWithMeshes(URDF, "/meshes", "ur3_hand", fetchImpl);
    expect(Object.keys(files).sort()).toEqual([
      "ur3_hand/meshes/rdsa_custom/custom_hand_0001/hand.stl",
      "ur3_hand/meshes/ur_description/meshes/ur3/collision/base.stl",
      "ur3_hand/meshes/ur_description/meshes/ur3/visual/base.dae",
      "ur3_hand/meshes/ur_description/meshes/ur3/visual/textures/steel.png",
      "ur3_hand/ur3_hand.urdf",
    ]);
    const urdf = files["ur3_hand/ur3_hand.urdf"] as string;
    expect(urdf).not.toContain("package://");
    expect(urdf).toContain(
      'filename="meshes/ur_description/meshes/ur3/visual/base.dae"',
    );
    expect(urdf).toContain(
      'filename="meshes/rdsa_custom/custom_hand_0001/hand.stl"',
    );
    expect(fetchImpl).toHaveBeenCalledTimes(3); // the DAE once
    customFiles.clear();
  });

  it("says which mesh is missing", async () => {
    const fetchImpl = vi.fn(
      async () => new Response("", { status: 404 }),
    ) as unknown as typeof fetch;
    await expect(
      urdfWithMeshes(URDF, "/meshes", "x", fetchImpl),
    ).rejects.toThrow(/ur_description\/meshes\/ur3\/visual\/base\.dae/);
  });
});

describe("the same folder as rdsa/rdsa/export/portable.py (#247)", () => {
  it("writes the files of portableCases.json", async () => {
    const answers = Object.fromEntries(
      Object.entries(portableCases.packageFiles).map(([path, text]) => [
        `/meshes/${path}`,
        text,
      ]),
    );
    const fetchImpl = vi.fn(async (url: string) =>
      url in answers
        ? new Response(answers[url])
        : new Response("", { status: 404 }),
    ) as unknown as typeof fetch;
    const files = await urdfWithMeshes(
      portableCases.urdf,
      "/meshes",
      portableCases.name,
      fetchImpl,
    );
    const decoded = Object.fromEntries(
      Object.entries(files).map(([path, data]) => [
        path,
        typeof data === "string" ? data : new TextDecoder().decode(data),
      ]),
    );
    expect(decoded).toEqual(portableCases.bundle);
  });
});
