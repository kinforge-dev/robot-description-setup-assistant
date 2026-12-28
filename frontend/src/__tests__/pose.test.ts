import type { URDFRobot } from "urdf-loader";
import { describe, expect, it } from "vitest";
import { formatJointValue, homePose, jointRange } from "../pose";

const robot = {
  joints: {
    turn: { jointType: "revolute", limit: { lower: -1, upper: 2 } },
    slide: { jointType: "prismatic", limit: { lower: 0.1, upper: 0.5 } },
    spin: { jointType: "continuous", limit: { lower: 0, upper: 0 } },
  },
} as unknown as URDFRobot;

describe("jointRange", () => {
  it("uses the limits of the joint, and a full turn without limits", () => {
    expect(jointRange(robot, "turn")).toEqual({ min: -1, max: 2, linear: false });
    expect(jointRange(robot, "slide")).toEqual({ min: 0.1, max: 0.5, linear: true });
    expect(jointRange(robot, "spin").max).toBeCloseTo(Math.PI);
  });
});

describe("homePose", () => {
  it("is zero, or the nearest value within the limits", () => {
    expect(
      homePose({ turn: jointRange(robot, "turn"), slide: jointRange(robot, "slide") }),
    ).toEqual({ turn: 0, slide: 0.1 });
  });
});

describe("formatJointValue", () => {
  it("shows degrees and millimeters", () => {
    expect(formatJointValue(Math.PI / 2, false)).toBe("90°");
    expect(formatJointValue(0.085, true)).toBe("85 mm");
    expect(formatJointValue(-0.001, false)).toBe("0°");
  });
});
