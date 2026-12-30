import { describe, expect, it } from "vitest";
import { specLine } from "../specs";
import { part } from "./fixtures";

const specs = { degrees_of_freedom: 6, payload_kg: 5, reach_mm: 850 };

describe("the line of a card", () => {
  it("names axes, payload and reach of an arm", () => {
    const arm = part({ id: "a", display_name: "A", category: "c", specifications: specs as never });
    expect(specLine(arm)).toBe("6 axes · 5 kg · 850 mm");
  });

  it("says that the kilograms of a gripper are what it can carry (#223)", () => {
    const gripper = part({
      id: "g",
      display_name: "G",
      category: "c",
      type: "end_effector",
      specifications: { payload_kg: 5 } as never,
    });
    expect(specLine(gripper)).toBe("payload 5 kg");
  });
});
