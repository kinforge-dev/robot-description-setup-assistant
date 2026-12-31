import { describe, expect, it } from "vitest";
import { cellUrdf } from "../cellUrdf";
import { errorsOf, inventory, validateScene, worldPoses, type Scene } from "../scene";
import { exampleScene } from "../workcellExample";
import {
  addFixture,
  addRobot,
  duplicateStation,
  edit,
  nudge,
  partsOf,
  readNumber,
  redo,
  remove,
  rename,
  setParent,
  setTransform,
  start,
  transformOf,
  undo,
  withMesh,
} from "../workcellModel";
import cases from "./sceneCases.json";

const xyzOf = (scene: Scene) =>
  Object.fromEntries([...worldPoses(scene)].map(([name, [, xyz]]) => [name, xyz]));

describe("the workcell designer's edits", () => {
  it("duplicates a station into independent names", () => {
    let state = start(exampleScene("demo_arm"));
    expect(state.scene.entities.filter((e) => e.kind === "robot").map((e) => e.id)).toEqual([
      "station_a_arm",
      "station_b_arm",
    ]);
    state = duplicateStation(state, "station_b", [0, 3200, 0]);
    expect(state.selected).toBe("station_c");
    const robots = state.scene.entities.filter((e) => e.kind === "robot");
    expect(robots.map((r) => (r.kind === "robot" ? [r.prefix, r.namespace] : []))).toEqual([
      ["station_a_", "station_a"],
      ["station_b_", "station_b"],
      ["station_c_", "station_c"],
    ]);
    expect(errorsOf(validateScene(state.scene))).toEqual([]);
    const arm = cases.arm;
    const cell = cellUrdf(state.scene, Object.fromEntries(robots.map((r) => [r.id, arm])));
    expect(cell.diagnostics).toEqual([]);
    const names = inventory(state.scene).map((f) => f.name);
    expect(new Set(names).size).toBe(names.length);
  });

  it("moves a conveyor with its camera and task poses once, and the other station stays", () => {
    const state = start(exampleScene("demo_arm"));
    const before = xyzOf(state.scene);
    const moved = nudge(state, "station_b_conveyor", 0, 100);
    const after = xyzOf(moved.scene);
    for (const name of ["station_b_conveyor", "station_b_camera", "station_b_pick"]) {
      expect(after[name][0]).toBeCloseTo(before[name][0] + 0.1, 12);
      expect(after[name].slice(1)).toEqual(before[name].slice(1));
    }
    for (const name of Object.keys(before).filter((n) => n.startsWith("station_a") || n.includes("pallet") || n.includes("arm"))) {
      expect(after[name]).toEqual(before[name]);
    }
    // Undo gives back every world transform exactly; redo the moved ones.
    expect(xyzOf(undo(moved).scene)).toEqual(before);
    expect(xyzOf(redo(undo(moved)).scene)).toEqual(after);
  });

  it("keeps world transforms through a save and a reopen", () => {
    const state = nudge(start(exampleScene("demo_arm")), "station_a", 1, 250);
    const reopened = JSON.parse(JSON.stringify(state.scene)) as Scene;
    expect(xyzOf(reopened)).toEqual(xyzOf(state.scene));
    expect(errorsOf(validateScene(reopened))).toEqual([]);
  });

  it("blocks a cyclic attachment and names the entity", () => {
    const state = setParent(start(exampleScene("demo_arm")), "station_a", "station_a_pallet", "top");
    const found = errorsOf(validateScene(state.scene));
    expect(found.map((d) => d.code)).toEqual(["SCENE_CYCLE"]);
    expect(found[0].entity).toBe("station_a");
  });

  it("refuses a number with a unit typed in, and a unit other than m in a file", () => {
    expect(readNumber("12 inch")).toBeNull();
    expect(readNumber("")).toBeNull();
    expect(readNumber(" -12.5 ")).toBe(-12.5);
    const scene = { ...exampleScene("demo_arm"), units: { length: "mm", angle: "rad" } };
    expect(errorsOf(validateScene(scene)).map((d) => d.code)).toEqual(["SCENE_INVALID_UNIT"]);
  });

  it("finds a missing private fixture mesh and names it", () => {
    let state = start(exampleScene("demo_arm"));
    const before = xyzOf(state.scene);
    state = withMesh(state, "station_a_pallet", { file: "pallet.stl", sha256: "b".repeat(64), scale_to_m: 0.001 });
    // The place stood on the envelope's top: now on the origin, at the same place in world.
    expect(state.scene.entities.find((e) => e.id === "station_a_place")?.parent).toEqual({ entity: "station_a_pallet", frame: "origin" });
    const after = xyzOf(state.scene);
    expect(after.station_a_place.every((v, i) => Math.abs(v - before.station_a_place[i]) < 1e-12)).toBe(true);
    expect(errorsOf(validateScene(state.scene, new Set(["b".repeat(64)])))).toEqual([]);
    const found = errorsOf(validateScene(state.scene, new Set()));
    expect(found.map((d) => [d.code, d.entity])).toEqual([["SCENE_FIXTURE_MISSING", "station_a_pallet"]]);
  });

  it("keeps a locked fixture in place, and moves it with its parent", () => {
    const state = start(exampleScene("demo_arm"));
    expect(nudge(state, "station_a_pedestal", 0, 10)).toBe(state);
    expect(setTransform(state, "station_a_pedestal", transformOf([1, 2, 3], [0, 0, 0]))).toBe(state);
    const moved = nudge(state, "station_a", 0, 10);
    expect(xyzOf(moved.scene).station_a_pedestal[0]).toBeCloseTo(xyzOf(state.scene).station_a_pedestal[0] + 0.01, 12);
  });

  it("adds, renames and removes with their references", () => {
    let state = start(exampleScene("demo_arm"));
    state = { ...state, selected: "station_a_pallet" };
    state = addFixture(state, "fence");
    expect(state.scene.entities[state.scene.entities.length - 1]).toMatchObject({ id: "fence", parent: { entity: "station_a_pallet", frame: "top" } });
    state = rename(state, "station_a_pallet", "station_a_pallet_1");
    expect(state.scene.entities.find((e) => e.id === "fence")?.parent?.entity).toBe("station_a_pallet_1");
    const count = state.scene.entities.length;
    state = remove(state, "station_a_pallet_1");
    expect(state.scene.entities.length).toBe(count - 3); // the pallet, its place and the fence
    state = addRobot({ ...state, selected: "station_b_pedestal" }, { arm: "x", end_effector: "g" });
    const robot = state.scene.entities[state.scene.entities.length - 1]!;
    expect(robot).toMatchObject({ kind: "robot", id: "robot", prefix: "robot_", parent: { entity: "station_b_pedestal", frame: "top" } });
    expect(robot.kind === "robot" && partsOf(robot.assembly)).toEqual({ arm: "x", end_effector: "g" });
    expect(errorsOf(validateScene(state.scene))).toEqual([]);
  });

  it("keeps at most a hundred steps", () => {
    let state = start(exampleScene("demo_arm"));
    for (let i = 0; i < 120; i += 1) state = edit(state, { ...state.scene, id: `cell_${i}` });
    expect(state.past.length).toBe(100);
  });
});
