import { describe, expect, it } from "vitest";
import example from "../designerExample.json";
// A glob, not an import: the Docker build type-checks frontend/ alone, without schemas/ next to it.
const shared = Object.values(
  import.meta.glob("../../../schemas/examples/robot-definition/two_link_arm.normalized.json", { eager: true, import: "default" }),
);
import {
  addFrame,
  addLink,
  applyDelete,
  canSave,
  commit,
  COMPONENT,
  diagnose,
  duplicate,
  findEntity,
  freeId,
  HISTORY_LIMIT,
  planDelete,
  redo,
  references,
  rename,
  rows,
  select,
  setField,
  start,
  targetOf,
  undo,
} from "../designerModel";
import { checkDefinition, type RobotDefinition } from "../robotDefinition";

const arm = () => structuredClone(example) as unknown as RobotDefinition;

describe("the two-link fixture", () => {
  it("is the file of schemas/examples, so the page and the Python tests use one fixture", () => {
    expect(shared).toHaveLength(1);
    expect(example).toEqual(shared[0]);
  });
});

describe("targets of diagnostics", () => {
  it("names the entity and the field of a path", () => {
    const d = arm();
    expect(targetOf(d, "links[1].geometry[0].mesh.unit")).toEqual({ id: "link1", field: "geometry.0.mesh.unit" });
    expect(targetOf(d, "joints[0].limit.lower")).toEqual({ id: "j1", field: "limit.lower" });
    expect(targetOf(d, "frames[2]")).toEqual({ id: "tool", field: "" });
    expect(targetOf(d, "provenance.joints.j1.limit.upper")).toEqual({ id: "j1", field: "limit.upper" });
    expect(targetOf(d, "root")).toEqual({ id: COMPONENT, field: "root" });
    expect(targetOf(d, "joints[9].axis")).toBeNull();
    expect(targetOf(d, null)).toBeNull();
  });

  it("puts the unknown mesh unit of the fixture on link1, and nothing blocks saving", () => {
    const found = diagnose(arm(), "urdf");
    expect(found.map((f) => [f.code, f.level, f.target])).toEqual([
      ["DEFINITION_MISSING_UNIT", "question", { id: "link1", field: "geometry.0.mesh.unit" }],
    ]);
    expect(canSave(found)).toBe(true);
    // The dynamic profile also asks for the mass of link1, which the fixture leaves unknown.
    expect(diagnose(arm(), "dynamic").some((f) => f.target?.id === "link1" && f.code.startsWith("DEFINITION_MISSING_"))).toBe(true);
  });

  it("calls a duplicate id a blocker and does not ask profile questions then", () => {
    const d = arm();
    d.frames![0].id = "flange";
    const found = diagnose(d, "urdf");
    expect(found.every((f) => f.level !== "question")).toBe(true);
    expect(found[0]).toMatchObject({ code: "DEFINITION_DUPLICATE_ID", level: "blocker", target: { id: "flange", field: "id" } });
    expect(canSave(found)).toBe(false);
  });
});

describe("the tree", () => {
  it("shows each link, its frames, then its joints and their links, once", () => {
    expect(rows(arm()).map((r) => `${"  ".repeat(r.depth)}${r.id}`)).toEqual([
      "@component",
      "  base_link",
      "    mount",
      "    j1",
      "      link1",
      "        flange",
      "        tool",
    ]);
  });

  it("lists what the root does not reach, as detached", () => {
    const d = arm();
    d.links!.push({ id: "spare" });
    d.frames!.push({ id: "lost", role: "reference", link: "gone" });
    const tail = rows(d).slice(-2);
    expect(tail).toEqual([
      { id: "spare", kind: "link", depth: 1, detached: true },
      { id: "lost", kind: "frame", depth: 1, detached: true },
    ]);
  });
});

describe("renaming", () => {
  it("changes the label only: the id, references, selection and undo stay", () => {
    let h = select(start(arm()), "link1");
    h = commit(h, rename(h.present.definition, "link1", "Forearm"), h.present.selection, "rename link1");
    const d = h.present.definition;
    expect(findEntity(d, "link1")?.item.name).toBe("Forearm");
    expect(h.present.selection).toBe("link1");
    expect(references(d, "link1").map((r) => `${r.id}.${r.field}`)).toEqual(["j1.child", "flange.link", "tool.link"]);
    expect(checkDefinition(d)).toEqual([]);
    expect(findEntity(undo(h).present.definition, "link1")?.item.name).toBe("Upper arm");
    // A label is no traced engineering value.
    expect(Object.keys(d.provenance!)).toEqual(Object.keys(arm().provenance!));
  });

  it("clears the label when the name is empty", () => {
    expect(findEntity(rename(arm(), "j1", "  "), "j1")?.item.name).toBeUndefined();
  });
});

describe("deleting", () => {
  it("refuses the root link and says what to do", () => {
    const plan = planDelete(arm(), "base_link");
    expect(plan.blocked).toMatch(/root link.*another link the root/);
    expect(() => applyDelete(arm(), plan)).toThrow();
  });

  it("lists everything a link takes with it, and undo restores the graph and the selection", () => {
    const before = select(start(arm()), "link1");
    const plan = planDelete(before.present.definition, "link1");
    expect(plan).toEqual({ id: "link1", remove: ["link1", "flange", "tool", "j1"], change: [], blocked: null });
    const after = commit(before, applyDelete(before.present.definition, plan), "base_link", "delete link1");
    const d = after.present.definition;
    expect(d.links!.map((l) => l.id)).toEqual(["base_link"]);
    expect(d.joints).toEqual([]);
    expect(d.frames!.map((f) => f.id)).toEqual(["mount"]);
    expect(Object.keys(d.provenance ?? {})).toEqual([]);
    const back = undo(after);
    expect(back.present.definition).toEqual(arm());
    expect(back.present.selection).toBe("link1");
    expect(redo(back).present.definition).toEqual(d);
  });

  it("leaves the child of a deleted joint detached and says so, and unhooks couplings", () => {
    let d = addLink(arm(), "link1", { id: "finger", type: "prismatic" }).definition;
    d = addLink(d, "link1", { id: "finger2", type: "prismatic" }).definition;
    d.joints!.find((j) => j.id === "finger2_joint")!.coupling = { joint: "finger_joint", multiplier: -1 };
    const plan = planDelete(d, "finger_joint");
    expect(plan.remove).toEqual(["finger_joint"]);
    expect(plan.change).toEqual([
      { id: "finger", what: "is left without a joint to the root" },
      { id: "finger2_joint", what: "loses its coupling to finger_joint" },
    ]);
    const next = applyDelete(d, plan);
    expect(findEntity(next, "finger2_joint")?.item).not.toHaveProperty("coupling");
    expect(rows(next).find((r) => r.id === "finger")?.detached).toBe(true);
  });

  it("removes a frame alone", () => {
    expect(planDelete(arm(), "tool")).toEqual({ id: "tool", remove: ["tool"], change: [], blocked: null });
  });
});

describe("editing fields", () => {
  it("stores SI, traces the field to the user and keeps other traces", () => {
    const d = setField(arm(), "j1", "origin.translation_m", [0, 0, 0.25]);
    expect(findEntity(d, "j1")?.item).toMatchObject({ origin: { translation_m: [0, 0, 0.25] } });
    expect(d.provenance!["joints.j1.origin.translation_m"]).toEqual({ provenance: "user" });
    expect(d.provenance!["joints.j1.limit.upper"].source).toBe("source:joint_table");
    expect(checkDefinition(d)).toEqual([]);
  });

  it("makes a cleared value unknown, with its trace gone", () => {
    const d = setField(arm(), "j1", "limit.upper", undefined);
    expect((findEntity(d, "j1")?.item as { limit?: unknown }).limit).toEqual({ lower: 0, effort: 10, velocity: 1.5 });
    expect(d.provenance).not.toHaveProperty("joints.j1.limit.upper");
    const none = setField(setField(setField(setField(d, "j1", "limit.lower", undefined), "j1", "limit.effort", undefined), "j1", "limit.velocity", undefined), "j1", "limit.upper", undefined);
    expect(findEntity(none, "j1")?.item).not.toHaveProperty("limit");
  });

  it("traces a geometry item as a whole and leaves the original definition alone", () => {
    const original = arm();
    const d = setField(original, "link1", "geometry.0.mesh.unit", "mm");
    expect(d.provenance!["links.link1.geometry"]).toEqual({ provenance: "user" });
    expect(diagnose(d, "urdf")).toEqual([]);
    expect(original).toEqual(arm());
  });

  it("never changes an id, and edits the component's own fields", () => {
    expect(() => setField(arm(), "j1", "id", "j2")).toThrow(/ids do not change/);
    expect(setField(arm(), COMPONENT, "root", "link1").root).toBe("link1");
  });
});

describe("adding and copying", () => {
  it("adds a link with a joint of the chosen type and nothing invented", () => {
    const { definition: d, selected } = addLink(arm(), "link1", { id: "wrist", type: "revolute" });
    expect(selected).toBe("wrist");
    expect(findEntity(d, "wrist_joint")?.item).toEqual({ id: "wrist_joint", type: "revolute", parent: "link1", child: "wrist" });
    const asks = diagnose(d, "urdf").filter((f) => f.target?.id === "wrist_joint").map((f) => f.code).sort();
    expect(asks).toEqual(expect.arrayContaining(["DEFINITION_MISSING_ORIGIN", "DEFINITION_MISSING_AXIS"]));
    expect(() => addLink(arm(), "j1", { type: "fixed" })).toThrow(/not a link/);
  });

  it("adds a frame with an unknown transform, under a free id", () => {
    const { definition: d, selected } = addFrame(arm(), "link1", "tcp", "tool");
    expect(selected).toBe("tool_2");
    expect(findEntity(d, "tool_2")?.item).toEqual({ id: "tool_2", role: "tcp", link: "link1" });
    expect(freeId(d, "Tool 2!")).toBe("tool_2_2");
  });

  it("copies a link with its joint and its traces, not the root", () => {
    const { definition: d, selected } = duplicate(arm(), "link1");
    expect(selected).toBe("link1_copy");
    expect(findEntity(d, "j1_copy")?.item).toMatchObject({ parent: "base_link", child: "link1_copy" });
    expect(d.provenance!["joints.j1_copy.limit.upper"]).toEqual(arm().provenance!["joints.j1.limit.upper"]);
    expect(checkDefinition(d)).toEqual([]);
    expect(() => duplicate(arm(), "base_link")).toThrow(/root/);
    expect(duplicate(arm(), "j1").selected).toBe("link1_copy");
    expect(duplicate(arm(), "tool").selected).toBe("tool_copy");
  });
});

describe("history", () => {
  it("keeps the last steps only and selection moves are no steps", () => {
    let h = start(arm());
    for (let i = 0; i < HISTORY_LIMIT + 5; i++) h = commit(h, setField(h.present.definition, "j1", "limit.effort", i + 1), "j1", "edit");
    expect(h.past).toHaveLength(HISTORY_LIMIT);
    const moved = select(h, "tool");
    expect(moved.past).toBe(h.past);
    expect(undo(start(arm()))).toEqual(start(arm()));
    expect(redo(start(arm()))).toEqual(start(arm()));
  });
});
