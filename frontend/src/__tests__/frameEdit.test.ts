import * as THREE from "three";
import { describe, expect, it } from "vitest";
import { addFrame, setField } from "../designerModel";
import { matrixOf, place } from "../designerScene";
import example from "../designerExample.json";
import {
  axisBetween,
  axisFrom,
  matrixOfPose,
  parentProblem,
  PlacementError,
  pointInParent,
  shownPose,
  toStored,
  travel,
} from "../frameEdit";
import { show, parse } from "../DesignerInspector";
import type { RobotDefinition } from "../robotDefinition";

const arm = () => structuredClone(example) as unknown as RobotDefinition;
const round = (v: number[]) => v.map((x) => Number(x.toFixed(12)) + 0);
const DEG = Math.PI / 180;

/** The two-link arm with its shoulder turned: link1 sits 0.1 m up, yawed 90 degrees, then tilted. */
function rotatedParent(): RobotDefinition {
  let d = setField(arm(), "j1", "origin.rpy_rad", [0.3, -0.2, Math.PI / 2]);
  d = setField(d, "j1", "origin.translation_m", [0.05, -0.02, 0.1]);
  return d;
}

const worldOf = (d: RobotDefinition, frame: string) => {
  const f = d.frames!.find((x) => x.id === frame)!;
  return place(d).links.get(f.link)!.clone().multiply(matrixOf(f.transform));
};

describe("a 90 degree mount with offsets (#302 acceptance)", () => {
  it("puts the tool at (0.1, 0.2, 0) m: 0.1 m along parent X, then 0.2 m along local X after a +Z yaw", () => {
    let d = addFrame(arm(), "base_link", "tcp", "tool_mount").definition;
    // 0.1 m along the parent's X, turned +90 degrees about Z.
    const mount = toStored(d, "tool_mount", "parent", { translation_m: [0.1, 0, 0], rpy_rad: [0, 0, 90 * DEG] });
    d = setField(d, "tool_mount", "transform", mount);
    // Then 0.2 m along its own (local) X.
    const moved = toStored(d, "tool_mount", "local", { translation_m: [0.2, 0, 0], rpy_rad: [0, 0, 0] });
    expect(round(moved.translation_m)).toEqual([0.1, 0.2, 0]);
    expect(round(moved.rpy_rad)).toEqual(round([0, 0, Math.PI / 2]));
    d = setField(d, "tool_mount", "transform", moved);
    expect(round(new THREE.Vector3().setFromMatrixPosition(worldOf(d, "tool_mount")).toArray())).toEqual([0.1, 0.2, 0]);
  });
});

describe("bases", () => {
  it("saves the same transform whether a pose is typed in world or in parent axes, under a rotated parent", () => {
    const d = rotatedParent();
    const target = { translation_m: [0.12, -0.04, 0.3] as [number, number, number], rpy_rad: [0.1, 0.2, -0.4] as [number, number, number] };
    // Typed in the parent: stored as typed.
    const fromParent = toStored(d, "tool", "parent", target);
    expect(fromParent).toEqual(target);
    // The world pose of that, typed back in the world basis, stores the same numbers.
    const withIt = setField(d, "tool", "transform", fromParent);
    const world = shownPose(withIt, "tool", "world")!;
    const fromWorld = toStored(withIt, "tool", "world", world);
    expect(round(fromWorld.translation_m)).toEqual(round(target.translation_m));
    expect(round(fromWorld.rpy_rad)).toEqual(round(target.rpy_rad));
    // And that world pose is an independent product: parent world (yawed by j1) times the transform.
    const expected = place(withIt).links.get("link1")!.clone().multiply(matrixOfPose(target));
    expect(round(new THREE.Vector3().setFromMatrixPosition(expected).toArray())).toEqual(round(world.translation_m));
  });

  it("shows world, parent and local without changing the definition", () => {
    const d = rotatedParent();
    const before = JSON.stringify(d);
    for (const b of ["world", "parent", "local", "world"] as const) shownPose(d, "tool", b);
    expect(JSON.stringify(d)).toBe(before);
    expect(shownPose(d, "tool", "local")).toEqual({ translation_m: [0, 0, 0], rpy_rad: [0, 0, 0] });
  });

  it("drifts nowhere over 100 unit toggles", () => {
    let text = show(0.1, "length", { length: "m", angle: "deg" });
    let value = 0.1;
    for (let i = 0; i < 100; i++) {
      const mm = show(value, "length", { length: "mm", angle: "deg" });
      value = parse(mm, "length", { length: "mm", angle: "deg" }) as number;
      text = show(value, "length", { length: "m", angle: "deg" });
    }
    expect(text).toBe("0.1");
    expect(value).toBe(0.1);
    let angle = Math.PI / 2;
    for (let i = 0; i < 100; i++) angle = parse(show(angle, "angle", { length: "m", angle: "deg" }), "angle", { length: "m", angle: "deg" }) as number;
    expect(angle).toBeCloseTo(Math.PI / 2, 12);
  });

  it("refuses world and local where there is nothing to convert from", () => {
    const d = setField(arm(), "j1", "origin", undefined);
    expect(() => toStored(d, "tool", "world", { translation_m: [0, 0, 0], rpy_rad: [0, 0, 0] })).toThrow(PlacementError);
    const f = addFrame(arm(), "base_link", "reference", "spot").definition;
    try {
      toStored(f, "spot", "local", { translation_m: [1, 0, 0], rpy_rad: [0, 0, 0] });
      throw new Error("no error");
    } catch (e) {
      expect((e as PlacementError).diagnostic.code).toBe("DESIGNER_LOCAL_NEEDS_POSE");
    }
  });
});

describe("picking", () => {
  it("turns a picked point of the root frame into the parent frame", () => {
    const d = rotatedParent();
    // A point 0.2 m along link1's x, found from the world matrix, comes back as (0.2, 0, 0).
    const world = new THREE.Vector3(0.2, 0, 0).applyMatrix4(place(d).links.get("link1")!).toArray() as [number, number, number];
    expect(round(pointInParent(d, "tool", world))).toEqual([0.2, 0, 0]);
  });

  it("makes an axis from two points, in the joint's frame, unit length", () => {
    const d = rotatedParent();
    const jointWorld = place(d).links.get("link1")!;
    // Two points along the joint frame's y, in world coordinates.
    const a = new THREE.Vector3(0, 0, 0).applyMatrix4(jointWorld).toArray() as [number, number, number];
    const b = new THREE.Vector3(0, 0.05, 0).applyMatrix4(jointWorld).toArray() as [number, number, number];
    expect(round(axisFrom(d, "j1", axisBetween(a, b)))).toEqual([0, 1, 0]);
    // Reversed: the sign follows the order of the points.
    expect(round(axisFrom(d, "j1", axisBetween(b, a)))).toEqual([0, -1, 0]);
  });

  it("refuses a zero-length axis with a diagnostic that says what to do", () => {
    try {
      axisFrom(arm(), "j1", axisBetween([0.1, 0.2, 0.3], [0.1, 0.2, 0.3]));
      throw new Error("no error");
    } catch (e) {
      const { diagnostic } = e as PlacementError;
      expect(diagnostic.code).toBe("DESIGNER_AXIS_DEGENERATE");
      expect(diagnostic.next_action).toMatch(/farther apart/);
    }
  });
});

describe("parents and travel", () => {
  it("refuses self-parenting and loops", () => {
    expect(parentProblem(arm(), "j1", "link1")?.code).toBe("DESIGNER_SELF_PARENT");
    expect(parentProblem(arm(), "j1", "base_link")).toBeNull();
  });

  it("gives the limits to show the subtree at, and moves the subtree there", () => {
    const d = arm();
    expect(travel(d, "j1")).toEqual({ min: 0, max: Math.PI });
    // At the upper limit (180 degrees about z), the flange at x = 0.2 in link1 sits at x = -0.2.
    const at = (values: Record<string, number>) => {
      const f = d.frames!.find((x) => x.id === "flange")!;
      return round(new THREE.Vector3().setFromMatrixPosition(place(d, values).links.get("link1")!.clone().multiply(matrixOf(f.transform))).toArray());
    };
    expect(at({})).toEqual([0.2, 0, 0.1]);
    expect(at({ j1: Math.PI })).toEqual([-0.2, 0, 0.1]);
  });
});
