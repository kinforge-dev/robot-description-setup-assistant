/**
 * Gripper commands in the browser (#296): the same as command_values in
 * rdsa/rdsa/authoring/gripper.py, checked against frontend/src/__tests__/gripperCases.json.
 * The command is the aperture (m) or the finger angle (rad); the leader joint takes
 * per_finger * (command - closed). A command outside closed..open is refused with the joint id.
 */
import type { Diagnostic } from "./assemblySpec";

export interface GripperCommand {
  kind: "aperture" | "angle";
  joint: string;
  closed?: number;
  open?: number;
  per_finger?: number;
}

export interface WithEndEffector {
  id: string;
  end_effector?: { command?: GripperCommand };
}

export class GripperError extends Error {
  constructor(readonly diagnostic: Diagnostic) {
    super(diagnostic.message);
  }
}

export function commandValues(
  d: WithEndEffector,
  command: number,
): Record<string, number> {
  const spec = d.end_effector?.command;
  if (
    !spec ||
    spec.closed == null ||
    spec.open == null ||
    spec.per_finger == null
  ) {
    throw new GripperError({
      code: "GRIPPER_NO_COMMAND",
      severity: "error",
      message: `${d.id} has no complete command (closed, open, per_finger)`,
      path: "end_effector.command",
      entity: d.id,
    });
  }
  const [low, high] = [spec.closed, spec.open].sort((a, b) => a - b);
  if (!(command >= low && command <= high)) {
    throw new GripperError({
      code: "GRIPPER_COMMAND_OUT_OF_RANGE",
      severity: "error",
      message: `${command} is outside ${low}..${high} for ${spec.joint}`,
      path: "command",
      entity: spec.joint,
      expected: [low, high],
      observed: command,
      unit: spec.kind === "aperture" ? "m" : "rad",
    });
  }
  return { [spec.joint]: spec.per_finger * (command - spec.closed) };
}
