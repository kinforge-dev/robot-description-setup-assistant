import type { RobotConfig } from "./api";

export interface PayloadAdvice {
  kind: "exceeded" | "unknown";
  text: string;
}

/** The catalog has a zero where a value is not known. */
const known = (value?: number) => (value && value > 0 ? value : null);

/**
 * Can the arm carry the gripper alone? Null if the catalog says nothing against it, which is
 * no proof: an adapter, a workpiece and the speed count too.
 */
export function payloadAdvice(
  arm?: RobotConfig,
  gripper?: RobotConfig,
): PayloadAdvice | null {
  if (!arm || !gripper) return null;
  const payload = known(arm.specifications?.payload_kg);
  const mass = known(gripper.specifications?.weight_kg);
  if (mass === null) {
    return {
      kind: "unknown",
      text: "The mass of the gripper is not known, so it cannot be compared with the payload of the arm.",
    };
  }
  if (payload === null) {
    return {
      kind: "unknown",
      text: "The payload of the arm is not known, so the mass of the gripper cannot be compared with it.",
    };
  }
  if (mass <= payload) return null;
  const excess = Number((mass - payload).toFixed(3));
  return {
    kind: "exceeded",
    text:
      `Gripper mass ${mass} kg exceeds the arm’s listed payload of ${payload} kg ` +
      `by ${excess} kg, before any adapter or workpiece.`,
  };
}
