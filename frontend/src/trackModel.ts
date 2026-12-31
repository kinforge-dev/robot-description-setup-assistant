/**
 * A recorded TCP path against the model (#330): the rdsa.tcp-track result of
 * rdsa/rdsa/applications/tracking.py, as the server, the CLI or a saved file gives it.
 * Nothing here computes a residual: the page shows what the report says.
 */

export type Vec3 = [number, number, number];
export type Quat = [number, number, number, number];
export type Status = "pass" | "fail" | "unknown" | "not_run";

export interface Diagnostic {
  code: string;
  severity?: string;
  message: string;
  next_action?: string | null;
  path?: string | null;
  entity?: string | null;
}

export interface Check {
  id: string;
  status: Status;
  required?: boolean;
  summary: string;
  diagnostics: Diagnostic[];
}

export interface Frame {
  xyz: Vec3;
  quat: Quat;
}

export interface Sample {
  index: number;
  t: number;
  row: number;
  set: "fit" | "holdout";
  method: "exact" | "interpolated" | "nearest";
  skew_s: number;
  q: number[];
  predicted: Frame;
  observed: Frame;
  has_orientation: boolean;
  residual: Vec3;
  residual_tool: Vec3;
  position_m: number;
  angle_rad: number | null;
  outlier: boolean;
}

export interface Stat {
  n: number;
  median: number;
  median_ci95: [number, number];
  p95: number;
  max: number;
  rms: number;
  worst: number;
}

export interface Hypothesis {
  id: string;
  kind: "position" | "orientation";
  estimate: Record<string, unknown>;
  ci95: Record<string, unknown>;
  identifiable: boolean;
  why: string;
  fit_rms: number | null;
  holdout_before: number | null;
  holdout_after: number | null;
  supported: boolean;
  rank: number | null;
}

export interface Draft {
  hypothesis: string;
  target: "model" | "calibration" | "mapping";
  change: string;
  values: Record<string, unknown>;
  holdout_before: number | null;
  holdout_after: number | null;
  status: "draft";
  applied: false;
  needs_review: true;
}

export type Conclusion =
  | "within_tolerance"
  | "supported"
  | "ambiguous"
  | "underdetermined"
  | "unexplained"
  | "no_data"
  | "unaligned";

export interface Track {
  schema: "rdsa.tcp-track";
  version: string;
  binding: {
    model_sha256: string;
    recording_sha256: string;
    calibration_revision: string | null;
    mapping_sha256: string;
  };
  base: string;
  model_frame: string;
  joints: string[];
  tolerance: { position_m: number; angle_rad: number };
  samples: Sample[];
  position: Stat | null;
  angle: Stat | null;
  direction: {
    base_m: Vec3;
    tool_m: Vec3;
    base_norm_m: number;
    tool_norm_m: number;
  } | null;
  exclusions: {
    unpaired: Record<string, number>;
    rejected_rows: Record<string, number>;
    outliers: { index: number; row: number; set: string; position_m: number }[];
    without_orientation: number;
  };
  separability: number | null;
  hypotheses: Hypothesis[];
  conclusion: Partial<Record<"position" | "orientation", Conclusion>>;
  explanation: Partial<Record<"position" | "orientation", string>>;
  drafts: Draft[];
  warnings: { timing: Diagnostic[]; frames: Diagnostic[]; evidence: Diagnostic[] };
  checks: Check[];
  report: { status: Status; binding: string; level: string };
  independent: boolean;
  redacted?: boolean;
}

export class TrackError extends Error {}

/** A result read from text, or a TrackError that says what is wrong with it. */
export function parseTrack(text: string): Track {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    throw new TrackError("This file is not JSON.");
  }
  const track = data as Partial<Track>;
  if (!track || typeof track !== "object" || track.schema !== "rdsa.tcp-track")
    throw new TrackError("This is not a recorded-path result (rdsa.tcp-track).");
  if (!/^1\./.test(String(track.version)))
    throw new TrackError(`Version ${String(track.version)} of rdsa.tcp-track is not known here.`);
  if (!Array.isArray(track.samples) || !Array.isArray(track.checks) || !track.report)
    throw new TrackError("The result has no samples, checks or report.");
  return track as Track;
}

export const CONCLUSION: Record<Conclusion, string> = {
  within_tolerance: "Within tolerance",
  supported: "Cause found",
  ambiguous: "Ambiguous",
  underdetermined: "Not enough evidence",
  unexplained: "Unexplained",
  no_data: "No data",
  unaligned: "Not aligned",
};

export const HYPOTHESIS: Record<string, string> = {
  world_offset: "Base shift",
  tool_offset: "Tool offset",
  world_and_tool: "Base shift and tool offset",
  timing: "Clock offset",
  tool_rotation: "Tool turned",
  world_rotation: "Base turned",
};

export const STATUS: Record<Status, string> = {
  pass: "Pass",
  fail: "Fail",
  unknown: "Unknown",
  not_run: "Not run",
};

export const mm = (m: number | null | undefined, digits = 2) =>
  m === null || m === undefined ? "–" : `${(m * 1000).toFixed(digits)} mm`;

export const mrad = (rad: number | null | undefined, digits = 2) =>
  rad === null || rad === undefined ? "–" : `${(rad * 1000).toFixed(digits)} mrad`;

/** The value of a hypothesis's kind, in its unit. */
export const amount = (h: Pick<Hypothesis, "kind">, value: number | null) =>
  h.kind === "position" ? mm(value) : mrad(value);

/** Its estimate in words, with the 95% half width. */
export function estimateText(h: Hypothesis): string {
  const e = h.estimate;
  const ci = h.ci95;
  if (typeof e.delay_s === "number")
    return `${(e.delay_s * 1000).toFixed(1)} ms ± ${((ci.delay_s as number) * 1000).toFixed(1)}`;
  if (Array.isArray(e.xyz_m)) {
    const xyz = (e.xyz_m as number[]).map((v) => (v * 1000).toFixed(2)).join(", ");
    return `(${xyz}) mm, ${mm(e.norm_m as number)} ± ${mm(ci.xyz_m as number)}`;
  }
  if (Array.isArray(e.world_xyz_m) && Array.isArray(e.tool_xyz_m)) {
    const f = (v: unknown) => (v as number[]).map((x) => (x * 1000).toFixed(2)).join(", ");
    return `base (${f(e.world_xyz_m)}) mm, tool (${f(e.tool_xyz_m)}) mm`;
  }
  if (typeof e.angle_rad === "number")
    return `${mrad(e.angle_rad)} ± ${mrad(ci.angle_rad as number)}`;
  return "–";
}

export type Order = "time" | "worst";
export type Filter = "all" | "fit" | "holdout" | "outliers";

/** The samples to list, in this order and with this filter. */
export function listed(samples: Sample[], order: Order, filter: Filter): Sample[] {
  const kept = samples.filter((s) =>
    filter === "all" ? true : filter === "outliers" ? s.outlier : s.set === filter,
  );
  return order === "time" ? kept : [...kept].sort((a, b) => b.position_m - a.position_m);
}

/** The sample nearest to a time. */
export function nearest(samples: Sample[], t: number): Sample | null {
  let best: Sample | null = null;
  for (const s of samples) if (!best || Math.abs(s.t - t) < Math.abs(best.t - t)) best = s;
  return best;
}

/** The warnings in their groups, kept apart from the model's own errors. */
export const WARNING_GROUPS = [
  ["timing", "Timing", "the clocks and the pairing, not the model"],
  ["frames", "Frames", "the calibration and the frames, not the model"],
  ["evidence", "Evidence", "where the observed poses come from"],
] as const;

/** Compare on the local server. The files go to it only. */
export async function trackOnService(
  body: {
    urdf: string;
    mapping: unknown;
    joints_csv: string;
    observations_csv: string;
    holdout_joints_csv?: string;
    holdout_observations_csv?: string;
    calibration?: unknown;
    tolerance?: { position_m: number; angle_rad: number };
  },
  signal?: AbortSignal,
): Promise<Track> {
  const response = await fetch("/api/track", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  const text = await response.text();
  if (!response.ok) {
    let detail: unknown = text;
    try {
      detail = (JSON.parse(text) as { detail?: unknown }).detail;
    } catch {
      /* the text itself */
    }
    const found = (detail as { diagnostics?: Diagnostic[] })?.diagnostics;
    throw new TrackError(
      found?.length
        ? found.map((d) => `${d.code}: ${d.message}`).join(" ")
        : typeof detail === "string"
          ? detail
          : `The server answered ${response.status}.`,
    );
  }
  return parseTrack(text);
}

/** What a result says without one recorded value, for sharing. */
export function redacted(track: Track): Track {
  return { ...track, samples: [], redacted: true };
}
