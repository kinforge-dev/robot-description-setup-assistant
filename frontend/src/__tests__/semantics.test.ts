import { describe, expect, it } from "vitest";
import { joinPieces } from "../custom";
import { parseOffset } from "../parts";
import { differences, semantics, type Semantics } from "../semantics";
import cases from "./semanticsCases.json";
import turnCases from "./turnCases.json";

/** Written by rdsa/test/test_hosted.py from rdsa/rdsa/assembly/semantics.py (#168). */
const python = cases as unknown as {
  tool: { urdf: string; semantics: Semantics };
  catalog: Semantics;
  turned: Semantics[];
  offsets: { text: string; offset: number[] | null }[];
};

describe("what a URDF means, as Python says it (#168)", () => {
  it("reads a tool of your own alike: meshes, shapes, mimic joints, small inertias", () => {
    expect(differences(semantics(python.tool.urdf), python.tool.semantics)).toEqual([]);
  });

  it("reads the website's model of a catalog assembly alike", () => {
    const urdf = turnCases.package.files["urdf/m_10ia_hand_stand.urdf"];
    expect(differences(semantics(urdf), python.catalog)).toEqual([]);
  });

  it("finds a deliberate mismatch", () => {
    const good = semantics(python.tool.urdf);
    const changed = (from: string, to: string) =>
      differences(good, semantics(python.tool.urdf.replace(from, to)));
    expect(changed('ixx="1e-9"', 'ixx="0"')).toEqual(["links tool_base inertial inertia 0: 1e-9 != 0"]);
    expect(changed('<link name="lost"/>', "")).toEqual(["links lost: only in the first"]);
    expect(changed('multiplier="1"', 'multiplier="-1"')).toEqual(["joints finger_b mimic multiplier: 1 != -1"]);
    expect(changed('xyz="0.01 0 0.03"', 'xyz="0.02 0 0.03"')).toContain("links tool_a frame 1: 0.01 != 0.02");
    expect(changed('1.5708"', '1.5708000001"')).toEqual([]); // within the tolerance
  });

  it.each(python.offsets)("takes and refuses the offset $text as the server does", ({ text, offset }) => {
    expect(parseOffset(text)).toEqual(offset);
  });

  it("puts a tool of your own on the flange, and keeps it as it is", () => {
    const arm = turnCases.package.alone.arm;
    const joined = semantics(
      joinPieces(
        [
          { id: "m_10ia", urdf: arm, flange: "tool0" },
          // Without its lost link, which joinPieces refuses (#160).
          { id: "tool", urdf: python.tool.urdf.replace('<link name="lost"/>', ""), flange: "" },
        ],
        "x",
      ),
    );
    const flange = joined.links.tool0.frame!;
    // The arm's flange of this test part sits at a place with no turn, so the tool only moves.
    expect(flange.slice(3)).toEqual([1, 0, 0, 0, 1, 0, 0, 0, 1]);
    for (const [name, link] of Object.entries(python.tool.semantics.links)) {
      if (name === "world" || !link.frame) continue; // "lost" has none
      const moved = link.frame.map((v, i) => (i < 3 ? v + flange[i] : v));
      expect(differences({ links: { [name]: joined.links[name] }, joints: {} } as Semantics, {
        links: { [name]: { ...link, frame: moved } },
        joints: {},
      } as Semantics)).toEqual([]);
    }
    for (const name of ["finger_a", "finger_b"]) {
      expect(joined.joints[name]).toEqual(python.tool.semantics.joints[name as "finger_a"]);
    }
  });
});
