/**
 * The rdsa.pose-study of rdsa/rdsa/applications/pose_study.py (#327), as the web app shows it.
 * The study is made by the server or an agent (study_pick_place); the page only reads it.
 */
export type SampleStatus = "feasible" | "collision" | "excluded" | "unresolved" | "not_found" | "skipped";
export type CheckStatus = "pass" | "fail" | "unknown" | "not_run";

export interface StudySample {
  key: string;
  base: string;
  waypoint: string;
  status: SampleStatus;
  seed_index?: number | null;
  q?: number[] | null;
  fk_position_residual_m?: number | null;
  fk_orientation_residual_rad?: number | null;
  joint_margin?: number | null;
  manipulability?: number | null;
  near_singular?: boolean | null;
  contacts: string[];
  collision: CheckStatus;
  seconds: number;
  reason: string;
}
export interface StudyCoverage {
  base: string;
  feasible: number;
  total: number;
  skipped: string[];
  worst_margin: number | null;
  failing_waypoint: string | null;
  cycle: CheckStatus;
  path_planning: CheckStatus;
}
export interface StudyTransition {
  base: string;
  start: string;
  end: string;
  status: CheckStatus;
  samples: number;
  blocked_at?: number | null;
  contacts: string[];
}
export interface PoseStudy {
  schema: "rdsa.pose-study";
  version: string;
  arm: string;
  chain: string;
  task_sha256: string;
  settings: Record<string, number | string>;
  collision_backend: string | null;
  samples: StudySample[];
  transitions: StudyTransition[];
  coverage: StudyCoverage[];
  reused: number;
  solved: number;
  limitations: string[];
}

export function readStudy(text: string): PoseStudy {
  const data = JSON.parse(text) as PoseStudy;
  if (data.schema !== "rdsa.pose-study") throw new Error("not an rdsa.pose-study");
  if (!Array.isArray(data.coverage) || !Array.isArray(data.samples))
    throw new Error("a pose study has coverage and samples");
  return data;
}

/** The sample worth looking at first for a base: the failing one, else the tightest. */
export function witnessOf(study: PoseStudy, base: string): StudySample | null {
  const mine = study.samples.filter((s) => s.base === base);
  return (
    mine.find((s) => s.status !== "feasible" && s.status !== "skipped") ??
    [...mine]
      .filter((s) => s.q)
      .sort((a, b) => (a.joint_margin ?? Infinity) - (b.joint_margin ?? Infinity))[0] ??
    null
  );
}

export const degrees = (q: number[]) => q.map((v) => Math.round(((v * 180) / Math.PI) * 100) / 100);
