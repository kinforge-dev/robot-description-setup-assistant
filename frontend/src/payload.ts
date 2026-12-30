import type { RobotConfig } from "./api";

/**
 * The payload rules of rdsa/rdsa/rules/payload.py (#242), for the browser. The arm's rated
 * payload, the gripper's rated payload, the tool's mass, adapter masses and the workpiece mass
 * are kept apart. Unknown is null, never zero. __tests__/payloadCases.json holds the cases of
 * rdsa/test/test_payload.py, which __tests__/payload.test.ts runs through these rules.
 */
export interface PayloadTerms {
  arm?: string | null;
  arm_rated_payload_kg?: number | null;
  gripper?: string | null;
  gripper_rated_payload_kg?: number | null;
  tool_mass_kg?: number | null;
  adapters?: { id: string; mass_kg?: number | null }[];
  workpiece_mass_kg?: number | null;
  required_rated_payload_kg?: number | null;
}

export type CheckStatus = "pass" | "fail" | "unknown" | "not_run";

export interface PayloadCheck {
  id: "rated_payload" | "gripper_payload" | "arm_payload";
  status: CheckStatus;
  codes: string[];
}

export interface PayloadResult {
  checks: PayloadCheck[];
  carried_lower_bound_kg: number;
  missing_terms: string[];
}

const EPSILON = 1e-9; // kg: equal is allowed, a gram over is not
const given = (value?: number | null): value is number =>
  value !== null && value !== undefined;

export function checkPayload(terms: PayloadTerms): PayloadResult {
  const checks: PayloadCheck[] = [];
  const add = (
    id: PayloadCheck["id"],
    status: CheckStatus,
    ...codes: string[]
  ) => checks.push({ id, status, codes });
  const rating = terms.arm_rated_payload_kg;
  const wanted = terms.required_rated_payload_kg;
  if (given(wanted) && terms.arm) {
    if (!given(rating)) add("rated_payload", "unknown");
    else if (rating + EPSILON < wanted)
      add("rated_payload", "fail", "ARM_RATED_PAYLOAD_BELOW_TASK");
    else add("rated_payload", "pass");
  }

  const workpiece = terms.workpiece_mass_kg;
  if (!terms.gripper || !given(workpiece)) add("gripper_payload", "not_run");
  else if (!given(terms.gripper_rated_payload_kg))
    add("gripper_payload", "unknown", "GRIPPER_PAYLOAD_UNKNOWN");
  else if (workpiece > terms.gripper_rated_payload_kg + EPSILON)
    add("gripper_payload", "fail", "GRIPPER_PAYLOAD_EXCEEDED");
  else add("gripper_payload", "pass");

  const known: number[] = [];
  const missing: string[] = [];
  if (terms.gripper) {
    if (given(terms.tool_mass_kg)) known.push(terms.tool_mass_kg);
    else missing.push(`mass of ${terms.gripper}`);
  }
  for (const adapter of terms.adapters ?? []) {
    if (given(adapter.mass_kg)) known.push(adapter.mass_kg);
    else missing.push(`mass of ${adapter.id}`);
  }
  if (given(workpiece)) known.push(workpiece);
  else missing.push("mass of the workpiece");
  const bound = Math.round(known.reduce((a, b) => a + b, 0) * 1e9) / 1e9;

  if (!terms.arm) add("arm_payload", "not_run");
  else if (!given(rating)) add("arm_payload", "unknown", "ARM_PAYLOAD_UNKNOWN");
  else if (bound > rating + EPSILON)
    add("arm_payload", "fail", "ARM_PAYLOAD_EXCEEDED");
  else if (missing.length)
    add("arm_payload", "unknown", "PAYLOAD_TERMS_MISSING");
  else add("arm_payload", "pass");
  return { checks, carried_lower_bound_kg: bound, missing_terms: missing };
}

export interface PayloadAdvice {
  kind: "exceeded" | "unknown";
  text: string;
}

/** The catalog has a zero where a value is not known. */
const known = (value?: number) => (value && value > 0 ? value : null);

/**
 * Can the arm carry the gripper alone? Null if the rules find nothing against it, which is
 * no proof: an adapter, a workpiece and the speed count too.
 */
export function payloadAdvice(
  arm?: RobotConfig,
  gripper?: RobotConfig,
): PayloadAdvice | null {
  if (!arm || !gripper) return null;
  const payload = known(arm.specifications.payload_kg);
  const mass = known(gripper.specifications.weight_kg);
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
  // The gripper alone: the workpiece is not known, so only an excess can be said.
  const result = checkPayload({
    arm: arm.id,
    arm_rated_payload_kg: payload,
    gripper: gripper.id,
    tool_mass_kg: mass,
  });
  if (result.checks.find((c) => c.id === "arm_payload")?.status !== "fail")
    return null;
  const excess = Number((mass - payload).toFixed(3));
  return {
    kind: "exceeded",
    text:
      `Gripper mass ${mass} kg exceeds the arm’s listed payload of ${payload} kg ` +
      `by ${excess} kg, before any adapter or workpiece.`,
  };
}
