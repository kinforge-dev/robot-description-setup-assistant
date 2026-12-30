import { part } from "./fixtures";
import { describe, expect, it } from "vitest";
import { EMPTY_SESSION, loadSession, parseSession, saveSession, type Session } from "../session";
import { EMPTY_FORM } from "../robotFilter";

const full: Session = {
  view: "builder",
  filter: { ...EMPTY_FORM, searchText: "m10", collaborativeOnly: true },
  typeFilter: "arm",
  assembly: {
    arm: part({ id: "ur3", display_name: "UR3", category: "universal_robots", type: "arm" }),
    base: part({ id: "table", display_name: "Table", category: "bases", type: "base" }),
  },
  turns: { grip: 90 },
  offsets: { grip: [0, 0, 25, 90, 0] },
  pose: { key: "ur3", pose: { joint_1: 0.5 } },
};

describe("the session of a tab", () => {
  it("comes back as it was saved", () => {
    saveSession(full);
    expect(loadSession()).toEqual(full);
  });

  it("is a first visit when there is nothing, or nothing sound", () => {
    for (const text of [null, "", "{", "[]", '"x"', JSON.stringify({ ...full })]) {
      expect(parseSession(text)).toEqual(EMPTY_SESSION);
    }
  });

  it("keeps what is sound and drops the rest", () => {
    const text = JSON.stringify({
      version: 1,
      view: "elsewhere",
      filter: { searchText: 5, category: "fanuc", extra: "x" },
      typeFilter: "wheel",
      assembly: {
        arm: { id: "ur3" },
        end_effector: { ...full.assembly.arm, type: "end_effector" },
        base: full.assembly.arm, // an arm is no base (#190)
        tool: full.assembly.arm,
      },
      turns: { a: "90", b: 45, c: null },
      offsets: { a: [1, 2, 3, 4, 5], b: [1, 2, 3], c: [1, 2, 3, 4, "x"] },
      pose: { key: 3, pose: { j1: 1, j2: "x" } },
    });
    expect(parseSession(text)).toEqual({
      view: "start",
      filter: { ...EMPTY_FORM, category: "fanuc" },
      typeFilter: "",
      assembly: { end_effector: { ...full.assembly.arm, type: "end_effector" } },
      turns: { b: 45 },
      offsets: { a: [1, 2, 3, 4, 5] },
      pose: { pose: { j1: 1 } },
    });
  });
});
