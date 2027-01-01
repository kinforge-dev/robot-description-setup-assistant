/** The readiness matrix of #331, as POST /api/readiness answers: the same projection as
 * rdsa-readiness and the MCP tool readiness_matrix. */
export type ReadinessState =
  "pass" | "fail" | "unknown" | "not_run" | "inapplicable";

export interface ReadinessRow {
  capability: string;
  title: string;
  status: ReadinessState;
  means: string;
  not_claimed: string;
  reason: string;
  freshness: "current" | "stale" | "unconfirmed" | "unchecked" | "none";
  evidence: string[];
  next_action: string | null;
}

export interface ReadinessMatrix {
  schema: "rdsa.readiness";
  version: string;
  target: string;
  title: string;
  rows: ReadinessRow[];
  notice: string;
  digest: string;
}

/** Words, never colour, carry the state. */
export const STATE_LABEL: Record<ReadinessState, string> = {
  pass: "PASS",
  fail: "FAIL",
  unknown: "UNKNOWN",
  not_run: "NOT_RUN",
  inapplicable: "N/A",
};

export const READINESS_TARGETS = [
  { id: "ros2_description", label: "ROS 2 package" },
  { id: "urdf", label: "URDF" },
  { id: "mjcf", label: "MuJoCo" },
  { id: "isaac_sim", label: "Isaac Sim" },
] as const;

/** The matrix of one report for a target, from the local server. */
export async function fetchReadiness(
  target: string,
  label: string,
  report: unknown,
  fetchImpl: typeof fetch = fetch,
): Promise<ReadinessMatrix> {
  const response = await fetchImpl("/api/readiness", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target, reports: [{ label, report }] }),
  });
  if (!response.ok) throw new Error(`The server answered ${response.status}.`);
  return (await response.json()) as ReadinessMatrix;
}
