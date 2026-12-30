import type { CategoryInfo, PartType, RobotConfig } from "../api";
import { FLANGES } from "../parts";

/** A part as the API sends it, with every field. Tests give only what they look at. */
export function part(
  given: Pick<RobotConfig, "id" | "display_name" | "category"> & Partial<RobotConfig>,
): RobotConfig {
  const type: PartType = given.type ?? "arm";
  return {
    type,
    description: "",
    flange: FLANGES[type],
    flange_rpy: "0 0 0",
    tcp: "",
    ...given,
    specifications: {
      degrees_of_freedom: 0,
      payload_kg: 0,
      reach_mm: 0,
      weight_kg: 0,
      repeatability_mm: 0,
      collaborative: false,
      ...given.specifications,
    },
  };
}

/** A brand as the API sends it. */
export function brand(given: Omit<CategoryInfo, "website"> & Partial<CategoryInfo>): CategoryInfo {
  return { website: "", ...given };
}
