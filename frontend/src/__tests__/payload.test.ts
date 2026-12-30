import { part as apiPart } from "./fixtures";
import { describe, expect, it } from "vitest";
import type { RobotConfig, RobotSpecifications } from "../api";
import { checkPayload, payloadAdvice, type PayloadTerms } from "../payload";
import cases from "./payloadCases.json";

const part = (specifications: Partial<RobotSpecifications>): RobotConfig =>
  apiPart({
    id: "x",
    display_name: "X",
    category: "c",
    specifications,
  } as RobotConfig);
const arm = (payload_kg?: number) => part({ payload_kg, weight_kg: 7 });
// The payload of a gripper is what it can grip, which does not matter here.
const gripper = (weight_kg?: number) => part({ payload_kg: 0.1, weight_kg });

describe("payloadAdvice", () => {
  it.each([
    [0.9, "0.4"], // Robotiq 2F-85
    [1.0, "0.5"], // Robotiq 2F-140
  ])("warns of a gripper of %s kg on an arm for 0.5 kg", (mass, excess) => {
    expect(payloadAdvice(arm(0.5), gripper(mass))).toEqual({
      kind: "exceeded",
      text:
        `Gripper mass ${mass} kg exceeds the arm’s listed payload of 0.5 kg ` +
        `by ${excess} kg, before any adapter or workpiece.`,
    });
  });

  it.each([
    [0.9, 0.9],
    [3, 0.9],
  ])(
    "has nothing to say for an arm for %s kg and a gripper of %s kg",
    (payload, mass) => {
      expect(payloadAdvice(arm(payload), gripper(mass))).toBeNull();
    },
  );

  it("says what is not known, and does not take it for zero", () => {
    expect(payloadAdvice(arm(0), gripper(0.9))).toEqual({
      kind: "unknown",
      text: "The payload of the arm is not known, so the mass of the gripper cannot be compared with it.",
    });
    expect(payloadAdvice(arm(3), gripper(0))?.text).toMatch(
      /^The mass of the gripper is not known/,
    );
    expect(payloadAdvice(part({}), part({}))?.kind).toBe("unknown");
    expect(payloadAdvice(arm(undefined), gripper(undefined))?.kind).toBe(
      "unknown",
    );
  });

  it("needs an arm and a gripper", () => {
    expect(payloadAdvice(arm(0.5), undefined)).toBeNull();
    expect(payloadAdvice(undefined, gripper(0.9))).toBeNull();
  });
});

describe("checkPayload, the rules of rdsa/rdsa/rules/payload.py", () => {
  it.each(cases.map((c) => [c.name, c] as const))("%s", (_name, c) => {
    const result = checkPayload(c.terms as PayloadTerms);
    expect(
      Object.fromEntries(result.checks.map((k) => [k.id, [k.status, k.codes]])),
    ).toEqual(c.expected.checks);
    expect(result.carried_lower_bound_kg).toBeCloseTo(
      c.expected.carried_lower_bound_kg,
      9,
    );
    expect(result.missing_terms).toEqual(c.expected.missing_terms);
  });
});
