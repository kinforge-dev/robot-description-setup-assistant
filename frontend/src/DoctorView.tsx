import {
  BookOpen,
  CircleAlert,
  CircleCheck,
  CircleHelp,
  CircleMinus,
  Download,
} from "lucide-react";
import { Fragment, useEffect, useMemo, useState } from "react";
import { DropZone } from "./DropZone";
import {
  diagnoseFile,
  fetchGuidance,
  GROUPS,
  shownFindings,
  STATUS_LABEL,
  type CheckStatus,
  type DoctorReport,
  type Finding,
  type Group,
  type Guidance,
} from "./doctor";
import {
  fetchReadiness,
  READINESS_TARGETS,
  STATE_LABEL,
  type ReadinessMatrix,
} from "./readiness";
import { HOSTED, REPOSITORY } from "./site";

const ICONS: Record<CheckStatus, typeof CircleCheck> = {
  pass: CircleCheck,
  fail: CircleAlert,
  unknown: CircleHelp,
  not_run: CircleMinus,
};

function Status({ status }: { status: CheckStatus }) {
  const Icon = ICONS[status];
  return (
    <span className={`doctor-status ${status}`}>
      <Icon aria-hidden /> {STATUS_LABEL[status]}
    </span>
  );
}

const plural = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`;

const text = (value: unknown) =>
  typeof value === "string" ? value : JSON.stringify(value);

type Help =
  | { state: "closed" }
  | { state: "loading" }
  | { state: "shown"; entry: Guidance | null }
  | { state: "failed"; message: string };

/** What a code means and how to recover, from the server's reviewed guidance (#325). */
function GuidancePanel({ code }: { code: string }) {
  const [help, setHelp] = useState<Help>({ state: "closed" });
  const open = help.state !== "closed";
  const toggle = () => {
    if (open) {
      setHelp({ state: "closed" });
      return;
    }
    setHelp({ state: "loading" });
    fetchGuidance(code).then(
      (entry) => setHelp({ state: "shown", entry }),
      (error: Error) => setHelp({ state: "failed", message: error.message }),
    );
  };
  return (
    <div className="doctor-guidance">
      <button
        type="button"
        className="doctor-guidance-toggle"
        aria-expanded={open}
        onClick={toggle}
      >
        <BookOpen aria-hidden /> {open ? "Hide guidance" : "What this means"}
      </button>
      {help.state === "loading" && <p>Loading…</p>}
      {help.state === "failed" && <p role="alert">{help.message}</p>}
      {help.state === "shown" && help.entry === null && (
        <p>
          No reviewed guidance for <code>{code}</code> yet. The message and the
          next step above are all RDSA says about it.
        </p>
      )}
      {help.state === "shown" && help.entry && (
        <div className="doctor-guidance-body" data-testid="guidance">
          <h4>{help.entry.title}</h4>
          <p>{help.entry.summary}</p>
          {help.entry.recovery.length > 0 && (
            <ol>
              {help.entry.recovery.map((step) => (
                <li key={step}>{step}</li>
              ))}
            </ol>
          )}
          {help.entry.verify.map((command) => (
            <p key={command}>
              Check with <code>{command}</code>
            </p>
          ))}
          <p className="doctor-source">
            {help.entry.id} v{help.entry.version}, {help.entry.source_revision}
          </p>
        </div>
      )}
    </div>
  );
}

function FindingItem({
  finding,
  codes,
}: {
  finding: Finding;
  codes: Map<string, string>;
}) {
  return (
    <li className={`doctor-finding ${finding.severity}`} data-testid="finding">
      <div className="doctor-finding-head">
        <span className="doctor-severity">{finding.severity}</span>
        <code className="doctor-code">{finding.code}</code>
        {finding.entity && (
          <span className="doctor-entity">{finding.entity}</span>
        )}
        {finding.role && <span className="doctor-role">{finding.role}</span>}
      </div>
      <p>{finding.message}</p>
      <dl className="doctor-facts">
        {finding.observed != null && finding.observed !== "" && (
          <>
            <dt>Observed</dt>
            <dd>
              <code>{text(finding.observed)}</code>
              {finding.unit ? ` ${finding.unit}` : ""}
            </dd>
          </>
        )}
        {finding.expected != null && (
          <>
            <dt>Expected</dt>
            <dd>
              <code>{text(finding.expected)}</code>
            </dd>
          </>
        )}
        {finding.next_action && (
          <>
            <dt>Next</dt>
            <dd>{finding.next_action}</dd>
          </>
        )}
        {finding.caused_by.length > 0 && (
          <>
            <dt>Caused by</dt>
            <dd>
              {finding.caused_by.map((id) => (
                <code key={id}>
                  {codes.get(id) ?? "?"} {id}
                </code>
              ))}
            </dd>
          </>
        )}
        {finding.repair && (
          <>
            <dt>Repair</dt>
            <dd>
              <code>
                {finding.repair.tool} {finding.repair.kind}
              </code>{" "}
              needs {finding.repair.needs}
            </dd>
          </>
        )}
        {finding.assumptions.map((assumption) => (
          <Fragment key={assumption}>
            <dt>Assumes</dt>
            <dd>{assumption}</dd>
          </Fragment>
        ))}
        <dt>Id</dt>
        <dd>
          <code>{finding.id}</code>{" "}
          <span className="doctor-source">{finding.source}</span>
        </dd>
      </dl>
      <GuidancePanel code={finding.code} />
    </li>
  );
}

/** What this report supports for a target (#331): the server's readiness projection. */
function Readiness({ report }: { report: DoctorReport }) {
  const [target, setTarget] = useState<string>("ros2_description");
  const [matrix, setMatrix] = useState<ReadinessMatrix | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    setError("");
    fetchReadiness(target, "doctor-report.json", report).then(
      (found) => live && setMatrix(found),
      (problem: Error) => live && setError(problem.message),
    );
    return () => {
      live = false;
    };
  }, [report, target]);
  return (
    <section className="readiness" aria-label="Readiness">
      <div className="readiness-head">
        <h3>What this report supports</h3>
        <label>
          Target{" "}
          <select value={target} onChange={(e) => setTarget(e.target.value)}>
            {READINESS_TARGETS.map(({ id, label }) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
        </label>
      </div>
      {error && <p role="alert">{error}</p>}
      {matrix && matrix.target === target && (
        <>
          <table className="readiness-table">
            <thead>
              <tr>
                <th scope="col">Capability</th>
                <th scope="col">State</th>
                <th scope="col">Why</th>
                <th scope="col">Not claimed</th>
              </tr>
            </thead>
            <tbody>
              {matrix.rows.map((row) => (
                <tr key={row.capability} className={`readiness-${row.status}`}>
                  <th scope="row">{row.title}</th>
                  <td>
                    <strong>{STATE_LABEL[row.status]}</strong>
                    {row.freshness === "stale" && <span> STALE</span>}
                  </td>
                  <td>
                    {row.reason}
                    {row.next_action && (
                      <span className="doctor-muted"> {row.next_action}</span>
                    )}
                    {row.evidence.map((link) => (
                      <code key={link} className="readiness-evidence">
                        {link}
                      </code>
                    ))}
                  </td>
                  <td>{row.status === "pass" ? row.not_claimed : "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="doctor-muted">
            {matrix.notice} Only this Doctor report is used here;{" "}
            <code>rdsa-readiness</code> and the MCP tool{" "}
            <code>readiness_matrix</code> also take verification, physics and
            runtime reports.
          </p>
        </>
      )}
    </section>
  );
}

function Report({ report }: { report: DoctorReport }) {
  const [groups, setGroups] = useState<Set<Group>>(new Set());
  const [errorsOnly, setErrorsOnly] = useState(false);
  const shown = shownFindings(report, groups, errorsOnly);
  const codes = useMemo(
    () => new Map(report.findings.map((f) => [f.id, f.code])),
    [report],
  );
  const primary = shown.filter((f) => report.primary.includes(f.id));
  const rest = shown.filter((f) => !report.primary.includes(f.id));
  const toggle = (group: Group) => {
    const next = new Set(groups);
    if (next.has(group)) next.delete(group);
    else next.add(group);
    setGroups(next);
  };
  const json = useMemo(
    () =>
      URL.createObjectURL(
        new Blob([JSON.stringify(report, null, 2)], {
          type: "application/json",
        }),
      ),
    [report],
  );
  return (
    <section className="doctor-report" aria-label="Doctor report">
      <div className="doctor-summary">
        <Status status={report.status} />
        <div>
          <h3>{report.entry ?? report.input}</h3>
          <p className="doctor-muted">
            {report.inputs.length} files read ·{" "}
            <code>{report.input_digest.slice(0, 23)}…</code>
          </p>
        </div>
        <a className="button small" href={json} download="doctor-report.json">
          <Download aria-hidden /> Report JSON
        </a>
      </div>
      <ul className="doctor-groups" aria-label="Groups">
        {GROUPS.map(({ id, label, what }) => {
          const group = report.groups.find((g) => g.id === id);
          if (!group) return null;
          return (
            <li key={id} className={`doctor-group ${group.status}`}>
              <button
                type="button"
                aria-pressed={groups.has(id)}
                onClick={() => toggle(id)}
                title={`Show only ${label.toLowerCase()} findings`}
              >
                <span className="doctor-group-name">{label}</span>
                <Status status={group.status} />
                <span className="doctor-muted">
                  {plural(group.errors, "error")} ·{" "}
                  {plural(group.warnings, "warning")}
                </span>
                <span className="doctor-what">{what}</span>
              </button>
            </li>
          );
        })}
      </ul>
      <div className="doctor-filter">
        <label>
          <input
            type="checkbox"
            checked={errorsOnly}
            onChange={(e) => setErrorsOnly(e.target.checked)}
          />{" "}
          Errors only
        </label>
        {shown.length < report.findings.length && (
          <span className="doctor-muted" role="status">
            {plural(report.findings.length - shown.length, "finding")} hidden by
            the filter. The status covers them all.
          </span>
        )}
      </div>
      {primary.length > 0 && (
        <>
          <h3>Probable primary faults</h3>
          <ol className="doctor-findings">
            {primary.map((f) => (
              <FindingItem key={f.id} finding={f} codes={codes} />
            ))}
          </ol>
        </>
      )}
      {rest.length > 0 && (
        <>
          <h3>Other findings</h3>
          <ul className="doctor-findings">
            {rest.map((f) => (
              <FindingItem key={f.id} finding={f} codes={codes} />
            ))}
          </ul>
        </>
      )}
      {report.findings.length === 0 && <p>No findings.</p>}
      {report.next_checks.length > 0 && (
        <p className="doctor-muted">Not run: {report.next_checks.join(", ")}</p>
      )}
      {report.tested_scope && <p className="doctor-muted">{report.tested_scope}</p>}
      <Readiness report={report} />
      <p className="doctor-muted">
        Not tested: {report.not_tested.join(", ")}. The same report, with the
        same ids, comes from <code>rdsa-doctor --json</code> and the MCP tool{" "}
        <code>diagnose_description</code>.
      </p>
    </section>
  );
}

/** Robot Doctor (#311): diagnose a URDF or a package ZIP with the local server. */
export function DoctorView() {
  const [files, setFiles] = useState<File[]>([]);
  const [report, setReport] = useState<DoctorReport | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const run = async (file: File, entry?: string) => {
    setBusy(true);
    setError("");
    try {
      setReport(await diagnoseFile(file, entry));
    } catch (problem) {
      setReport(null);
      setError(problem instanceof Error ? problem.message : String(problem));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="doctor">
      <div className="doctor-intro">
        <h2>Robot Doctor</h2>
        <p>
          Diagnose a URDF or a ROS 2 description package someone gave you: what
          fails, which link or joint it is, what probably causes what, and what
          to do next. Nothing in the files is run, and they go only to the RDSA
          server on this computer.
        </p>
      </div>
      {HOSTED ? (
        <p className="doctor-notice" role="note">
          Robot Doctor needs the RDSA server on your computer (
          <code>./run.sh</code>), or run <code>rdsa-doctor</code>. This website
          has no server, so it diagnoses nothing.{" "}
          <a href={`${REPOSITORY}/blob/master/docs/doctor.md`}>How it works</a>
        </p>
      ) : (
        <>
          <DropZone
            label="Robot description"
            title="Drop a .urdf or a package .zip"
            hint="A ZIP of the package folder includes its meshes"
            accept=".urdf,.zip"
            files={files}
            invalid={!!error && !report}
            onFiles={(chosen) => {
              setFiles(chosen);
              if (chosen[0]) void run(chosen[0]);
            }}
          />
          {busy && <p role="status">Diagnosing…</p>}
          {error && (
            <p className="doctor-notice" role="alert">
              {error}
            </p>
          )}
          {report?.needs_choice && (
            <div
              className="doctor-choice"
              role="group"
              aria-label="Choose a description"
            >
              <p>
                {report.entry_points.length} descriptions were found. Which one
                should be diagnosed?
              </p>
              {report.entry_points.map((entry) => (
                <button
                  key={entry}
                  type="button"
                  className="button small"
                  onClick={() => void run(files[0], entry.split("!/").pop())}
                >
                  {entry}
                </button>
              ))}
            </div>
          )}
          {report && !report.needs_choice && <Report report={report} />}
        </>
      )}
    </main>
  );
}
