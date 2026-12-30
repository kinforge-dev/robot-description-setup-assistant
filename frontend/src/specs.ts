import type { RobotConfig } from "./api";

export interface Spec {
  label: string;
  value: string;
}

/** The known specifications. Most catalog entries have a zero where data is missing. */
export function knownSpecs({ specifications: s, type }: RobotConfig): Spec[] {
  if (type === "base") return [];
  const number = (label: string, value: number, unit: string): Spec[] =>
    value > 0 ? [{ label, value: `${value} ${unit}`.trim() }] : [];
  return [
    ...number("Axes", s.degrees_of_freedom, ""),
    ...number("Payload", s.payload_kg, "kg"),
    ...number("Reach", s.reach_mm, "mm"),
    ...number("Weight", s.weight_kg, "kg"),
    ...number("Repeatability", s.repeatability_mm, "mm"),
    ...(s.collaborative ? [{ label: "Collaborative", value: "Yes" }] : []),
  ];
}

/** One line for a card, such as "6 axes · 5 kg · 850 mm". */
export function specLine(robot: RobotConfig): string {
  const specs = Object.fromEntries(
    knownSpecs(robot).map(({ label, value }) => [label, value]),
  );
  const axes = specs.Axes && `${specs.Axes} ${specs.Axes === "1" ? "axis" : "axes"}`;
  // A gripper has no axes or reach, and its kilograms alone could be its weight.
  if (robot.type === "end_effector") return specs.Payload ? `payload ${specs.Payload}` : "";
  return [axes, specs.Payload, specs.Reach].filter(Boolean).join(" · ");
}
