import { describe, expect, it } from "vitest";
import { joinPieces, matchFile, readArm } from "../custom";
import { treeProblems } from "../tree";
import cases from "./treeCases.json";

describe("one tree from world", () => {
  it.each(cases)("as the server says: $problem", ({ urdf, problem }) => {
    const problems = treeProblems(urdf).join("; ");
    if (problem) expect(problems).toContain(problem);
    else expect(problems).toBe("");
  });

  const arm = (extra: string) => `<robot name="fixture">
    <link name="root"/><link name="one"/><link name="spacer"/><link name="two"/>
    <joint name="j1" type="continuous"><parent link="root"/><child link="one"/><axis xyz="0 0 1"/></joint>
    <joint name="offset" type="fixed"><parent link="one"/><child link="spacer"/></joint>
    <joint name="j2" type="continuous"><parent link="spacer"/><child link="two"/><axis xyz="0 1 0"/></joint>
    ${extra}</robot>`;

  it("refuses an arm with a link of two parents, a loop, or a joint to no link", () => {
    expect(() => readArm(arm(""), "a", [])).not.toThrow();
    expect(() =>
      readArm(arm('<joint name="extra" type="fixed"><parent link="root"/><child link="two"/></joint>'), "a", []),
    ).toThrow(/link two has 2 parents: j2, extra/);
    expect(() =>
      readArm(arm('<joint name="back" type="fixed"><parent link="two"/><child link="one"/></joint>'), "a", []),
    ).toThrow(/parents|cycle/);
    expect(() =>
      readArm(arm('<joint name="g" type="fixed"><parent link="two"/><child link="ghost"/></joint>'), "a", []),
    ).toThrow(/child link ghost does not exist/);
  });

  it("refuses a join that does not give one tree", () => {
    const part = '<robot name="p"><link name="world"/><link name="x"/><joint name="m" type="fixed"><parent link="world"/><child link="x"/></joint></robot>';
    expect(() => joinPieces([{ id: "p", urdf: part, flange: "x" }], "r")).not.toThrow();
    const loose = part.replace("</robot>", '<link name="lost"/></robot>');
    expect(() => joinPieces([{ id: "p", urdf: loose, flange: "x" }], "r")).toThrow(
      /not connected to world: lost/,
    );
  });
});

describe("the file of a mesh", () => {
  const urdf = `<robot name="r"><link name="base"/><link name="tip">
    <visual><geometry><mesh filename="package://r/visual/tip.dae"/></geometry></visual>
    <collision><geometry><mesh filename="package://r/collision/tip.dae"/></geometry></collision></link>
    <joint name="j" type="revolute"><parent link="base"/><child link="tip"/><axis xyz="0 0 1"/>
    <limit lower="-1" upper="1" effort="1" velocity="1"/></joint></robot>`;

  it("is not the visual one for a missing collision one", () => {
    for (const paths of [["r/visual/tip.dae"], ["mine/visual/tip.dae"]]) {
      const read = readArm(urdf, "a", paths);
      expect(read.missing).toEqual(["package://r/collision/tip.dae"]);
      expect(read.urdf).toContain("package://r/collision/tip.dae");
    }
  });

  it("keeps both when both are there, in any order", () => {
    for (const paths of [
      ["mine/visual/tip.dae", "mine/collision/tip.dae"],
      ["mine/collision/tip.dae", "mine/visual/tip.dae"],
    ]) {
      const read = readArm(urdf, "a", paths);
      expect(read.missing).toEqual([]);
      expect(read.urdf).toContain("rdsa_custom/a/mine/visual/tip.dae");
      expect(read.urdf).toContain("rdsa_custom/a/mine/collision/tip.dae");
    }
  });

  it("is no one file of two for two addresses in other folders", () => {
    // One tip.dae picked alone could be either.
    expect(readArm(urdf, "a", ["tip.dae"]).missing).toEqual([
      "package://r/visual/tip.dae",
      "package://r/collision/tip.dae",
    ]);
    // Two files that fit equally well are no answer either.
    expect(matchFile("package://r/tip.stl", ["a/tip.stl", "b/tip.stl"])).toBeUndefined();
  });

  it("may be one file for the same address used twice", () => {
    const same = urdf.replace("package://r/collision/tip.dae", "package://r/visual/tip.dae");
    expect(readArm(same, "a", ["tip.dae"]).missing).toEqual([]);
  });
});
