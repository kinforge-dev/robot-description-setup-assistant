import { describe, expect, it } from "vitest";
import { knownSpecs, specLine } from "../specs";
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

  it("gives the tool point of a gripper in millimetres (#215)", () => {
    const gripper = part({
      id: "g",
      display_name: "G",
      category: "c",
      type: "end_effector",
      tcp: "0 0 0.149",
    });
    expect(knownSpecs(gripper)).toContainEqual({ label: "Tool point", value: "149 mm out" });
    const aside = part({ id: "h", display_name: "H", category: "c", type: "end_effector", tcp: "0.01 0 0.2" });
    expect(knownSpecs(aside)).toContainEqual({ label: "Tool point", value: "x 10, y 0, z 200 mm" });
  });
});
