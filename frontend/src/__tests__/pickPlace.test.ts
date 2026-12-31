import { describe, expect, it } from "vitest";
import type { RobotConfig } from "../api";
import { normalize, screenTask, type PickPlaceTask } from "../pickPlace";
import data from "./pickPlaceCases.json";

// The synthetic catalog of rdsa/test/test_pick_place.py, as the app lists parts.
const parts = data.catalog.map(
  (p) =>
    ({
      id: p.id,
      display_name: p.id,
      category: p.brand,
      type: p.type,
      specifications: {
        degrees_of_freedom: p.specifications.axes,
        payload_kg: p.specifications.payload_kg,
        reach_mm: p.specifications.reach_mm,
        weight_kg: p.specifications.weight_kg,
        repeatability_mm: 0,
        collaborative: p.specifications.collaborative,
      },
    }) as RobotConfig,
);

describe("the pick-and-place screen says what the Python rules say", () => {
  it.each(data.cases.map((c) => [c.name, c] as const))("%s", (_name, c) => {
    const result = screenTask(c.task as PickPlaceTask, parts);
    expect(result.carriedLowerBoundKg).toBe(c.carried_lower_bound_kg);
    expect(result.gripper).toBe(c.gripper);
    expect(result.question?.field ?? null).toBe(c.question);
    expect(result.clarifications.map((q) => q.field)).toEqual(c.clarifications);
    const found = Object.fromEntries(
      [...result.candidates, ...result.excluded].map((a) => [
        a.id,
        { status: a.status, checks: Object.fromEntries(a.checks.map((k) => [k.id, k.status])) },
      ]),
    );
    expect(found).toEqual(c.candidates);
    for (const [id, pose] of Object.entries(c.flange_in_world as unknown as Record<string, number[] | null>)) {
      const mine = result.flangeInWorld[id];
      if (pose === null) expect(mine).toBeNull();
      else pose.forEach((v, i) => expect(mine![i]).toBeCloseTo(v, 12));
    }
  });
});

describe("units", () => {
  it("gives identical transforms in mm and m", () => {
    const [, complete, metres] = data.cases;
    const a = normalize(complete.task as PickPlaceTask);
    const b = normalize(metres.task as PickPlaceTask);
    expect(a.flange).toEqual(b.flange);
    expect(a.tcp).toEqual(b.tcp);
  });

  it("never reads an unknown rating as zero", () => {
    const draft = data.cases[0];
    const result = screenTask(draft.task as PickPlaceTask, parts);
    const open = result.candidates.find((a) => a.id === "arm_no_payload")!;
    expect(open.status).toBe("incomplete");
    expect(open.ratedPayloadKg).toBeNull();
  });
});
