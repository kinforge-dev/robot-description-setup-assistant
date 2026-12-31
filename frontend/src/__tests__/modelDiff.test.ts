import { describe, expect, it } from "vitest";
import example from "../compareExample/diff.json";
import {
  ambiguousNames,
  asText,
  configurations,
  counterpart,
  DiffError,
  flatRows,
  groupRows,
  parseDiff,
  posesOf,
  roleOf,
  showValue,
  summary,
  textOnly,
  toleranceOf,
  type Change,
  type ModelDiff,
} from "../modelDiff";

const diff = parseDiff(example);
const mm = { length: "mm", angle: "deg" } as const;

/** The example with other changes, matches and notes. */
function variant(over: Partial<ModelDiff>): ModelDiff {
  return parseDiff({ ...structuredClone(example), ...over });
}

const change = (over: Partial<Change>): Change => ({
  code: "JOINT_ORIGIN_MOVED",
  category: "physical",
  affects: ["kinematics"],
  kind: "joint",
  entity: "palm_joint",
  message: "moved",
  ...over,
});

describe("reading a comparison", () => {
  it("reads the example that rdsa.changes wrote, and nothing that is not one", () => {
    expect(diff.status).toBe("changed");
    expect(diff.changes.map((c) => c.code)).toEqual(["JOINT_ORIGIN_MOVED", "GEOMETRY_REMOVED"]);
    expect(() => parseDiff({ schema: "rdsa.handover" })).toThrow(DiffError);
    expect(() => parseDiff(null)).toThrow(/python3 -m rdsa.changes/);
    expect(() => parseDiff({ ...example, version: "2.0" })).toThrow(/version 2.0/);
    expect(() => parseDiff({ ...example, changes: undefined })).toThrow(/no changes list/);
  });

  it("groups the changes by category, what changes the robot first", () => {
    const d = variant({
      changes: [
        change({ code: "TEXT_ONLY_CHANGED", category: "formatting", kind: "model", entity: "arm" }),
        change({ code: "MESH_UNREAD", category: "unknown", kind: "geometry", entity: "palm" }),
        change({}),
        change({ code: "MATERIAL_CHANGED", category: "visual", kind: "geometry", entity: "palm" }),
      ],
    });
    const groups = groupRows(d);
    expect(groups.map((g) => g.category)).toEqual(["physical", "visual", "unknown", "formatting"]);
    expect(flatRows(groups).map((r) => r.change.code)).toEqual(["JOINT_ORIGIN_MOVED", "MATERIAL_CHANGED", "MESH_UNREAD", "TEXT_ONLY_CHANGED"]);
    expect(new Set(flatRows(groups).map((r) => r.key)).size).toBe(4);
  });
});

describe("pairs that are a guess", () => {
  const d = variant({
    matches: [
      { kind: "link", before: "tool_a_palm", after: "tool_b_palm", by: "suggested", certain: false },
      { kind: "link", before: "gripper", after: "hand", by: "rename", certain: true },
    ],
    diagnostics: [{ code: "LINK_MATCH_UNCERTAIN", entity: "finger_x, finger_y", observed: ["finger_z"], message: "?" }],
    changes: [change({ kind: "link", entity: "tool_a_palm", code: "LINK_REMOVED" }), change({ kind: "link", entity: "gripper", renamed_to: "hand" })],
  });

  it("are names of either side that a suggestion or LINK_MATCH_UNCERTAIN gives", () => {
    const unsure = ambiguousNames(d);
    expect([...unsure.before].sort()).toEqual(["finger_x", "finger_y", "tool_a_palm"]);
    expect([...unsure.after].sort()).toEqual(["finger_z", "tool_b_palm"]);
  });

  it("have no counterpart, so that nothing is overlaid on a guess", () => {
    expect(counterpart(d, "tool_a_palm")).toBeNull();
    expect(counterpart(d, "finger_x")).toBeNull();
    expect(counterpart(d, "gripper")).toBe("hand");
    expect(counterpart(d, "link_1")).toBe("link_1");
    expect(flatRows(groupRows(d)).map((r) => r.ambiguous)).toEqual([true, false]);
  });
});

describe("numbers and words", () => {
  it("shows values in the units chosen, without float noise", () => {
    const moved = diff.changes[0];
    expect(showValue(moved.before, moved.unit, mm)).toBe("(0, 0, 20) mm");
    expect(showValue(moved.delta, moved.unit, mm)).toBe("(0, 0, 15) mm");
    expect(showValue(moved.delta, moved.unit, { length: "m", angle: "rad" })).toBe("(0, 0, 0.015) m");
    expect(showValue(1.249e-16, "m", mm)).toBe("0 mm");
    expect(showValue(Math.PI / 2, "rad", mm)).toBe("90 deg");
    expect(showValue(null, "m", mm)).toBe("none");
    expect(showValue("box", null, mm)).toBe("box");
    expect(showValue({ a: 1 }, null, mm)).toBe('{"a":1}');
    expect(toleranceOf(diff, "m", mm)).toBe("0.001 mm");
    expect(toleranceOf(diff, "rad", { length: "m", angle: "rad" })).toBe("0.000001 rad");
    expect(toleranceOf(diff, "kg", mm)).toBe("0.000001 kg");
    expect(toleranceOf(diff, null, mm)).toBeNull();
  });

  it("says added, removed or changed in words, not only in color", () => {
    expect(summary(diff.changes[1])).toBe("Removed: link palm no longer has its collision box");
    expect(summary(change({ code: "JOINT_ADDED", message: "new" }))).toBe("Added: new");
    expect(summary(diff.changes[0])).toMatch(/^Changed: /);
  });

  it("knows a collision change from a visual one", () => {
    expect(roleOf(diff.changes[1])).toBe("collision");
    expect(roleOf(change({ category: "visual", kind: "geometry", affects: ["visual"], role: "visual 0" }))).toBe("visual");
    expect(roleOf(diff.changes[0])).toBeNull();
  });

  it("lists the poses a change explains, at each configuration", () => {
    expect(configurations(diff).map((c) => c.name)).toEqual(["zero", "home"]);
    expect(configurations({ ...diff, poses: [] })).toEqual([{ name: "zero", joints: {} }]);
    const poses = posesOf(diff, diff.changes[0]);
    expect(poses.map((p) => [p.configuration, p.frame])).toEqual([["zero", "tcp"], ["home", "tcp"]]);
    for (const p of poses) expect(p.distance_m).toBeCloseTo(0.015, 12);
    expect(posesOf(diff, diff.changes[0], "home")).toHaveLength(1);
    expect(posesOf(diff, diff.changes[1])).toEqual([]);
  });

  it("writes the whole result as text", () => {
    const text = asText(diff, mm);
    expect(text).toContain("Status: changed");
    expect(text).toContain("Physical (2)");
    expect(text).toContain("- Changed: the origin of joint palm_joint moved 15 mm [(0, 0, 20) mm -> (0, 0, 35) mm]");
    expect(text).toContain("- tcp at home: changed, moved 15 mm, from palm_joint origin.xyz");
    const unsure = variant({
      matches: [{ kind: "link", before: "palm", after: "hand", by: "suggested", certain: false }],
      diagnostics: [{ code: "LINK_MATCH_UNCERTAIN", message: "palm is not in the candidate", next_action: "Pass a rename." }],
      complete: false,
    });
    const t = asText(unsure, mm);
    expect(t).toContain("(incomplete)");
    expect(t).toContain("(pairing uncertain, not overlaid)");
    expect(t).toContain("- LINK_MATCH_UNCERTAIN: palm is not in the candidate Pass a rename.");
  });

  it("knows when only the text changed", () => {
    expect(textOnly(diff)).toBe(false);
    expect(textOnly(variant({ status: "equivalent", changes: [change({ category: "formatting", code: "TEXT_ONLY_CHANGED" })] }))).toBe(true);
  });
});
