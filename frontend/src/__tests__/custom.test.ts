import { part as apiPart } from "./fixtures";
import { describe, expect, it } from "vitest";
import {
  CustomPartError,
  joinPieces,
  joinWithFrames,
  matchFile,
  meshPartUrdf,
  newId,
  readArm,
  type MeshPart,
} from "../custom";
import { meshPackages, packageFiles } from "../customAssembly";
import { crc32, zipFiles } from "../zip";

const ARM = `<?xml version="1.0"?>
<robot name="my_arm">
  <link name="base_link"><visual><geometry><mesh filename="package://my_arm/meshes/base.stl"/></geometry></visual></link>
  <joint name="joint_1" type="revolute">
    <parent link="base_link"/><child link="link_1"/>
    <axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/>
  </joint>
  <link name="link_1"><visual><geometry><mesh filename="meshes/link_1.STL"/></geometry></visual></link>
  <joint name="joint_2" type="fixed"><parent link="link_1"/><child link="flange"/></joint>
  <link name="flange"/>
  <joint name="joint_cam" type="fixed"><parent link="base_link"/><child link="camera"/></joint>
  <link name="camera"/>
</robot>`;

const xml = (text: string) => new DOMParser().parseFromString(text, "application/xml");
const names = (text: string, tag: string) =>
  Array.from(xml(text).documentElement.children)
    .filter((e) => e.nodeName === tag)
    .map((e) => e.getAttribute("name"));
const parentOf = (text: string, joint: string) =>
  Array.from(xml(text).getElementsByTagName("joint"))
    .find((j) => j.getAttribute("name") === joint)
    ?.getElementsByTagName("parent")[0]
    .getAttribute("link");

const gripper: MeshPart = {
  id: "custom_hand_0001",
  type: "end_effector",
  name: "Hand",
  files: [],
  mesh: "hand.stl",
  scale: 0.001,
  meshXyz: [0, 0, 0],
  meshRpy: [0, 0, 0],
  mountXyz: [0, 0, 0.12],
  mountRpy: [0, 0, 0],
  mass: 1.2,
  size: [0.1, 0.1, 0.12],
  center: [0, 0, 0.06],
};

describe("custom parts", () => {
  it("names a part so that it never has the name of another", () => {
    expect(newId("My Gripper (v2)", () => 0.5)).toBe("custom_my_gripper_v2_i000");
    expect(newId("??", () => 0)).toBe("custom_part_0000");
  });

  it("finds the file that a mesh address means", () => {
    const paths = ["meshes/base.stl", "meshes/link_1.STL", "other/base.stl"];
    expect(matchFile("package://my_arm/meshes/base.stl", paths)).toBe("meshes/base.stl");
    expect(matchFile("file:///home/me/meshes/link_1.STL", paths)).toBe("meshes/link_1.STL");
    expect(matchFile("package://x/meshes/nothing.stl", paths)).toBeUndefined();
  });

  it("reads an arm, puts it on world and points its meshes at the browser", () => {
    const arm = readArm(ARM, "custom_arm_0001", ["meshes/base.stl", "meshes/link_1.STL"]);
    expect(arm.missing).toEqual([]);
    expect(arm.flange).toBe("flange");
    expect(arm.links).toEqual(["base_link", "link_1", "flange", "camera"]);
    expect(parentOf(arm.urdf, "custom_arm_0001_mount")).toBe("world");
    expect(arm.urdf).toContain('filename="package://rdsa_custom/custom_arm_0001/meshes/base.stl"');
    expect(arm.urdf).toContain('filename="package://rdsa_custom/custom_arm_0001/meshes/link_1.STL"');
  });

  it("says which meshes are missing", () => {
    expect(readArm(ARM, "a", ["meshes/base.stl"]).missing).toEqual(["meshes/link_1.STL"]);
  });

  it("refuses xacro, a robot without joints that move, and a forest", () => {
    expect(() => readArm('<robot xmlns:xacro="x"/>', "a", [])).toThrow(/xacro/);
    expect(() => readArm('<robot name="r"><link name="a"/></robot>', "a", [])).toThrow(
      /not an arm/,
    );
    const two = ARM.replace('<joint name="joint_cam" type="fixed"><parent link="base_link"/>', '<joint name="joint_cam" type="fixed"><parent link="elsewhere"/>').replace("</robot>", '<link name="elsewhere"/></robot>');
    expect(() => readArm(two, "a", [])).toThrow(CustomPartError);
  });

  it("writes a gripper of one mesh, with its tool point and mass", () => {
    const urdf = meshPartUrdf(gripper);
    expect(names(urdf, "link")).toEqual(["world", "custom_hand_0001_link", "custom_hand_0001_flange"]);
    expect(urdf).toContain('scale="0.001 0.001 0.001"');
    expect(urdf).toContain('<mass value="1.2"/>');
    expect(urdf).toContain('xyz="0 0 0.12"');
    expect(meshPartUrdf({ ...gripper, mass: 0 })).not.toContain("<inertial>");
  });

  it("keeps the inertia of a small, light part", () => {
    // 10 g in a 10 mm cube: m (y² + z²) / 12 = 1.66667e-7 kg m², not 0.
    const urdf = meshPartUrdf({ ...gripper, mass: 0.01, size: [0.01, 0.01, 0.01] });
    expect(urdf).toContain('ixx="1.66667e-7"');
    expect(urdf).toContain('izz="1.66667e-7"');
    // And 0.2 kg in a 5 cm box keeps its digits: 8.33333e-5, not 0.000083.
    expect(meshPartUrdf({ ...gripper, mass: 0.2, size: [0.05, 0.05, 0.05] })).toContain(
      'ixx="0.0000833333"',
    );
  });

  it("puts each part on the flange of the one below", () => {
    const arm = readArm(ARM, "custom_arm_0001", ["meshes/base.stl", "meshes/link_1.STL"]);
    const base = `<robot name="stand"><link name="world"/><joint name="stand_mount" type="fixed"><parent link="world"/><child link="stand_link"/></joint><link name="stand_link"/><joint name="m" type="fixed"><parent link="stand_link"/><child link="mount_point"/></joint><link name="mount_point"/></robot>`;
    const urdf = joinPieces(
      [
        { id: "stand", urdf: base, flange: "mount_point", flangeRpy: "0 0 1.5" },
        { id: "custom_arm_0001", urdf: arm.urdf, flange: "flange" },
        { id: gripper.id, urdf: meshPartUrdf(gripper), flange: "custom_hand_0001_flange" },
      ],
      "custom_arm_0001_custom_hand_0001_stand",
    );
    expect(names(urdf, "link").filter((n) => n === "world")).toHaveLength(1);
    expect(parentOf(urdf, "stand_mount")).toBe("world");
    // The turn of the base gets a link of its own, as in rdsa/rdsa/assembly.
    expect(parentOf(urdf, "stand_flange_joint")).toBe("mount_point");
    expect(parentOf(urdf, "custom_arm_0001_mount")).toBe("stand_flange");
    expect(parentOf(urdf, "custom_hand_0001_mount")).toBe("flange");
  });

  it("turns a part about the flange below it, and names the frames to show", () => {
    const arm = readArm(ARM, "custom_arm_0001", ["meshes/base.stl", "meshes/link_1.STL"]);
    const catalogGripper = `<robot name="g"><link name="world"/><joint name="g_mount" type="fixed"><parent link="world"/><child link="g_base"/></joint><link name="g_base"/></robot>`;
    const { urdf, frames } = joinWithFrames(
      [
        { id: "custom_arm_0001", urdf: arm.urdf, flange: "flange" },
        { id: "g", urdf: catalogGripper, flange: "", yaw: Math.PI / 2 },
      ],
      "x",
    );
    expect(parentOf(urdf, "g_turn_joint")).toBe("flange");
    expect(parentOf(urdf, "g_mount")).toBe("g_turn");
    expect(urdf).toMatch(/<joint name="g_turn_joint"[^]*?rpy="0 0 1.570796"/);
    expect(frames).toEqual([
      { link: "base_link", kind: "mount" },
      { link: "flange", kind: "flange" },
      { link: "g_base", kind: "mount" },
    ]);
  });

  it("moves a part off the flange below it, also without a turn (#218)", () => {
    const catalogGripper = `<robot name="g"><link name="world"/><joint name="g_mount" type="fixed"><parent link="world"/><child link="g_base"/></joint><link name="g_base"/></robot>`;
    const urdf = joinPieces(
      [
        { id: "custom_hand_0001", urdf: meshPartUrdf(gripper), flange: "custom_hand_0001_flange" },
        { id: "g", urdf: catalogGripper, flange: "", offset: [10, 0, 25, 90, 0] },
      ],
      "x",
    );
    expect(parentOf(urdf, "g_mount")).toBe("g_turn");
    expect(urdf).toMatch(/<joint name="g_turn_joint"[^]*?xyz="0.01 0 0.025" rpy="1.570796 0 0"/);
  });

  it("refuses two parts with the same names", () => {
    const one = meshPartUrdf(gripper);
    expect(() =>
      joinPieces(
        [
          { id: "a", urdf: one, flange: "custom_hand_0001_flange" },
          { id: "b", urdf: one, flange: "custom_hand_0001_flange" },
        ],
        "x",
      ),
    ).toThrow(/two parts have a joint named "custom_hand_0001_mount"/);
  });
});

describe("the package of a custom assembly", () => {
  it("has the meshes, points the URDF at them and depends on the catalog packages", async () => {
    const part = {
      ...gripper,
      files: [{ path: "hand.stl", data: new Blob(["solid hand"]) }],
    };
    const urdf = joinPieces(
      [
        {
          id: "ur3",
          urdf: `<robot name="ur3"><link name="world"/><joint name="j" type="fixed"><parent link="world"/><child link="tool0"/></joint><link name="tool0"><visual><geometry><mesh filename="package://ur_description/meshes/ur3/base.dae"/></geometry></visual></link></robot>`,
          flange: "tool0",
        },
        { id: part.id, urdf: meshPartUrdf(part), flange: "custom_hand_0001_flange" },
      ],
      "ur3_custom_hand_0001",
    );
    const files = await packageFiles(
      {
        arm: apiPart({ id: "ur3", display_name: "UR3", category: "ur", type: "arm" }),
        end_effector: apiPart({
          id: part.id,
          display_name: "Hand",
          category: "custom",
          type: "end_effector",
          custom: true,
        }),
      },
      new Map([[part.id, part]]),
      urdf,
      {},
      { turns: { [part.id]: 270 }, offsets: { [part.id]: [0, 0, 10, 0, 0] } },
    );
    const name = "ur3_hand_0001_bringup";
    expect(Object.keys(files).sort()).toEqual(
      [
        "CMakeLists.txt",
        "README.md",
        "assembly.json",
        "config/pose.yaml",
        "launch/view.launch.py",
        "meshes/custom_hand_0001/hand.stl",
        "package.xml",
        "rviz/view.rviz",
        "urdf/ur3_hand_0001.urdf",
      ].map((p) => `${name}/${p}`),
    );
    const own = files[`${name}/urdf/ur3_hand_0001.urdf`] as string;
    expect(own).toContain(`package://${name}/meshes/custom_hand_0001/hand.stl`);
    expect(meshPackages(own)).toEqual([name, "ur_description"]);
    expect(files[`${name}/package.xml`]).toContain("<exec_depend>ur_description</exec_depend>");
    expect(files[`${name}/launch/view.launch.py`]).toContain('"urdf", "ur3_hand_0001.urdf"');
    // #168: assembly.json as the app writes it, with what this page could not check.
    const recipe = JSON.parse(files[`${name}/assembly.json`] as string);
    expect(recipe).toMatchObject({ version: 1, id: "ur3_hand_0001", revision: null });
    expect(recipe.parts).toEqual([
      { type: "arm", id: "ur3", name: "UR3", custom: false, turn_degrees: 0, offset: [0, 0, 0, 0, 0] },
      { type: "end_effector", id: part.id, name: "Hand", custom: true, turn_degrees: -90, offset: [0, 0, 10, 0, 0] },
    ]);
    expect(recipe.packages).toEqual({ ur_description: null });
    expect(recipe.checks.all_meshes_exist).toBeNull();
    expect(recipe.checks.unchecked_meshes.every((m: string) => m.startsWith("package://ur_description/"))).toBe(true);
    // #217: where MoveIt comes in.
    expect(files[`${name}/README.md`]).toContain("MoveIt Setup Assistant on `urdf/ur3_hand_0001.urdf`");
  });
});

describe("zip", () => {
  it("has the CRC-32 of the standard", () => {
    expect(crc32(new TextEncoder().encode("123456789"))).toBe(0xcbf43926);
  });

  it("writes a file that starts and ends as a zip file does", async () => {
    const zip = zipFiles({ "a/b.txt": "hello", "a/c.bin": new Uint8Array([1, 2, 3]) });
    const bytes = new Uint8Array(await zip.arrayBuffer());
    const view = new DataView(bytes.buffer);
    expect(view.getUint32(0, true)).toBe(0x04034b50);
    const end = bytes.length - 22;
    expect(view.getUint32(end, true)).toBe(0x06054b50);
    expect(view.getUint16(end + 10, true)).toBe(2);
  });
});

describe("joining parts with names of their own", () => {
  const arm = (flange: string, grey = "0.5 0.5 0.5 1") =>
    `<robot name="a"><material name="grey"><color rgba="${grey}"/></material>` +
    `<link name="base"><visual><geometry><box size="1 1 1"/></geometry><material name="grey"/></visual></link>` +
    `<joint name="j" type="fixed"><parent link="base"/><child link="${flange.replace(/&/g, "&amp;")}"/></joint>` +
    `<link name="${flange.replace(/&/g, "&amp;")}"/>` +
    `<joint name="m" type="fixed"><parent link="world"/><child link="base"/></joint></robot>`;
  const hand = (grey: string) =>
    `<robot name="h"><material name="grey"><color rgba="${grey}"/></material>` +
    `<link name="hand"><visual><geometry><box size="1 1 1"/></geometry><material name="grey"/></visual></link>` +
    `<joint name="hm" type="fixed"><parent link="world"/><child link="hand"/></joint></robot>`;

  it("takes any link name for a flange, also with & in it (#177)", () => {
    const { urdf } = joinWithFrames(
      [
        { id: "a", urdf: arm("tool&0"), flange: "tool&0", flangeRpy: "0 0 1" },
        { id: "h", urdf: hand("0.5 0.5 0.5 1"), flange: "", yaw: 0.5 },
      ],
      "a_h",
    );
    const doc = new DOMParser().parseFromString(urdf, "application/xml");
    const parents = [...doc.getElementsByTagName("parent")].map((p) => p.getAttribute("link"));
    expect(parents).toContain("tool&0");
  });

  it("keeps each part's own colour when two use the same material name (#178)", () => {
    const { urdf } = joinWithFrames(
      [
        { id: "a", urdf: arm("tool0"), flange: "tool0" },
        { id: "h", urdf: hand("1 0 0 1"), flange: "" },
      ],
      "a_h",
    );
    const doc = new DOMParser().parseFromString(urdf, "application/xml");
    const top = [...doc.documentElement.children].filter((e) => e.tagName === "material");
    const colour = (name: string) =>
      top.find((m) => m.getAttribute("name") === name)!.firstElementChild!.getAttribute("rgba");
    const used = (link: string) =>
      [...doc.getElementsByTagName("link")]
        .find((l) => l.getAttribute("name") === link)!
        .getElementsByTagName("material")[0]
        .getAttribute("name")!;
    expect(colour(used("base"))).toBe("0.5 0.5 0.5 1");
    expect(colour(used("hand"))).toBe("1 0 0 1");
  });

  it("keeps one material when two parts define the same colour", () => {
    const { urdf } = joinWithFrames(
      [
        { id: "a", urdf: arm("tool0"), flange: "tool0" },
        { id: "h", urdf: hand("0.5 0.5 0.5 1"), flange: "" },
      ],
      "a_h",
    );
    expect(urdf.match(/<material name="grey">/g)).toHaveLength(1);
  });
});
