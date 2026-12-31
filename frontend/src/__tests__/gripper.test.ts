// Gripper commands in the browser, against the cases of rdsa/test/test_gripper.py (#296).
import cases from "./gripperCases.json";
import {
  checkDefinition,
  readiness,
  type RobotDefinition,
} from "../robotDefinition";
import { GripperError, commandValues, type WithEndEffector } from "../gripper";

describe("gripper commands (#296)", () => {
  it.each(cases.grippers.map((c) => [c.name, c] as const))(
    "%s maps as Python",
    (_, c) => {
      const d = c.definition as unknown as WithEndEffector & RobotDefinition;
      expect(checkDefinition(d)).toEqual([]);
      expect(readiness(d, "kinematic")).toEqual([]);
      for (const step of c.commands) {
        if ("values" in step) {
          const values = commandValues(d, step.command);
          for (const [joint, value] of Object.entries(
            step.values as Record<string, number>,
          )) {
            expect(values[joint]).toBeCloseTo(value, 15);
          }
        } else {
          try {
            commandValues(d, step.command);
            throw new Error("expected a refusal");
          } catch (error) {
            expect(error).toBeInstanceOf(GripperError);
            expect((error as GripperError).diagnostic.code).toBe(step.code);
            expect((error as GripperError).diagnostic.entity).toBe(step.entity);
          }
        }
      }
    },
  );

  it("refuses a tool without a command", () => {
    expect(() => commandValues({ id: "cup" }, 0)).toThrow(GripperError);
  });
});
