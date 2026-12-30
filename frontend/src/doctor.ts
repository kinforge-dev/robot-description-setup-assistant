/**
 * Robot Doctor in the browser (#311): sends one .urdf or package .zip to the local server, which
 * diagnoses it with the same service as rdsa-doctor and the MCP tool diagnose_description, and
 * returns the same report (rdsa.doctor/1) with the same finding ids. Nothing is diagnosed in the
 * browser, so there is no second engine; the website without a server has no Doctor.
 */

export type CheckStatus = "pass" | "fail" | "unknown" | "not_run";
export type Severity = "error" | "warning" | "info";
export type Group =
  "structure" | "resources" | "kinematics" | "physical" | "target";

export const GROUPS: { id: Group; label: string; what: string }[] = [
  {
    id: "structure",
    label: "Structure",
    what: "Files found, XML and the link tree",
  },
  {
    id: "resources",
    label: "Resources",
    what: "Mesh files, package references and scale",
  },
  {
    id: "kinematics",
    label: "Kinematics",
    what: "Joints, axes, limits and mimics",
  },
  { id: "physical", label: "Physical", what: "Masses and inertias" },
  {
    id: "target",
    label: "Target readiness",
    what: "Xacro expansion and runtimes",
  },
];

export interface Finding {
  id: string;
  group: Group;
  check: string;
  source: string;
  code: string;
  severity: Severity;
  category: string | null;
  message: string;
  path: string | null;
  entity: string | null;
  role: string | null;
  expected: unknown;
  observed: unknown;
  unit: string | null;
  evidence: string | null;
  assumptions: string[];
  next_action: string | null;
  primary: boolean;
  caused_by: string[];
  repair: {
    tool: string;
    kind: string;
    needs: string;
    inspection_id: string;
  } | null;
}

export interface GroupSummary {
  id: Group;
  status: CheckStatus;
  checks: string[];
  errors: number;
  warnings: number;
  blocked_by: string[];
}

export interface DoctorReport {
  schema_version: "rdsa.doctor/1";
  input: string;
  status: CheckStatus;
  outcome: string;
  exit_code: number;
  summary: string;
  entry: string | null;
  entry_points: string[];
  needs_choice: boolean;
  groups: GroupSummary[];
  findings: Finding[];
  findings_dropped: number;
  primary: string[];
  inputs: { path: string; size: number; sha256: string; role: string }[];
  input_digest: string;
  tested_scope: string;
  not_tested: string[];
  next_checks: string[];
  executed: string[];
}

export const STATUS_LABEL: Record<CheckStatus, string> = {
  pass: "PASS",
  fail: "FAIL",
  unknown: "UNKNOWN",
  not_run: "NOT_RUN",
};

/** The upload's name as the server takes it: a plain .urdf or .zip file name. */
export function uploadName(name: string): string | null {
  const plain = name
    .replace(/[^A-Za-z0-9._ -]/g, "_")
    .replace(/^[^A-Za-z0-9]+/, "");
  return /\.(urdf|zip)$/i.test(plain) && plain.length <= 125
    ? plain.replace(/\.(urdf|zip)$/i, (m) => m.toLowerCase())
    : null;
}

/** Diagnose one file on the local server. entry picks a description when there are several. */
export async function diagnoseFile(
  file: File,
  entry?: string,
  fetchImpl: typeof fetch = fetch,
): Promise<DoctorReport> {
  const name = uploadName(file.name);
  if (!name) throw new Error("Choose a .urdf file or a .zip of the package.");
  const query = new URLSearchParams({ name });
  if (entry) query.set("entry", entry);
  const response = await fetchImpl(`/api/doctor?${query}`, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: file,
  });
  if (!response.ok) {
    let message = `The server answered ${response.status}.`;
    try {
      const body = (await response.json()) as {
        detail?:
          | string
          | { diagnostics?: { message: string; next_action?: string }[] };
      };
      const detail = body.detail;
      if (typeof detail === "string") message = detail;
      else if (detail?.diagnostics?.length)
        message = [
          detail.diagnostics[0].message,
          detail.diagnostics[0].next_action,
        ]
          .filter(Boolean)
          .join(". ");
    } catch {
      // keep the status
    }
    throw new Error(message);
  }
  return (await response.json()) as DoctorReport;
}

/** The findings to show: of the chosen groups and at least as severe. Never changes status. */
export function shownFindings(
  report: DoctorReport,
  groups: ReadonlySet<Group>,
  errorsOnly: boolean,
): Finding[] {
  return report.findings.filter(
    (f) =>
      (groups.size === 0 || groups.has(f.group)) &&
      (!errorsOnly || f.severity === "error"),
  );
}

/** One entry of the guidance index (#325), as GET /api/guidance/<id> answers. */
export interface Guidance {
  id: string;
  kind: string;
  version: number;
  title: string;
  summary: string;
  units: string[];
  recovery: string[];
  verify: string[];
  related: string[];
  examples: string[];
  source: "curated" | "declared";
  source_revision: string;
  availability: {
    status: "available" | "unavailable";
    reasons: { message: string }[];
  };
}

/** The reviewed guidance for a diagnostic code, or null when there is none for it yet. */
export async function fetchGuidance(
  code: string,
  fetchImpl: typeof fetch = fetch,
): Promise<Guidance | null> {
  const response = await fetchImpl(
    `/api/guidance/${encodeURIComponent(`diagnostic:${code}`)}`,
  );
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`The server answered ${response.status}.`);
  return (await response.json()) as Guidance;
}
