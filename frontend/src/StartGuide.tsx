/**
 * The three ways in for a first-time visitor (#332): browse and assemble, author from geometry,
 * inspect a description. Each says what runs in this page and what needs RDSA on your computer.
 * What the page can see is checked in Capabilities, which the start screen keeps behind an icon.
 */
import { Check, Copy, RotateCw, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { CAPABILITIES_COMMAND, inspectCommand } from "./commands";
import { BASE, HOSTED, REPOSITORY } from "./site";

/** PASS, FAIL, UNKNOWN or NOT_RUN, as everywhere in RDSA. */
export type Status = "PASS" | "FAIL" | "UNKNOWN" | "NOT_RUN";

export function CopyCommand({ command, label }: { command: string; label: string }) {
  const [copied, setCopied] = useState<"yes" | "no" | null>(null);
  return (
    <div className="copy-command">
      <code aria-label={label}>{command}</code>
      <button
        type="button"
        className="button small"
        onClick={() =>
          void navigator.clipboard
            ?.writeText(command)
            .then(() => setCopied("yes"))
            .catch(() => setCopied("no"))
        }
        title="Copy the command"
      >
        {copied === "yes" ? <Check aria-hidden /> : <Copy aria-hidden />} {copied === "yes" ? "Copied" : copied === "no" ? "Select and copy it" : "Copy"}
      </button>
    </div>
  );
}

interface Check {
  name: string;
  status: Status;
  detail: string;
}

/** Whether the local RDSA service answers, without waiting long or retrying on its own. */
export function useServiceCheck(timeoutMs = 3000) {
  const [state, setState] = useState<{ status: Status | "CHECKING"; detail: string }>(
    HOSTED
      ? { status: "NOT_RUN", detail: "This website has no RDSA service. Install RDSA on your computer for packages, approval and simulators." }
      : { status: "CHECKING", detail: "Asking the RDSA service on this computer…" },
  );
  const abort = useRef<AbortController | null>(null);
  const run = useCallback(() => {
    if (HOSTED) return;
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    const timer = setTimeout(() => controller.abort("timeout"), timeoutMs);
    setState({ status: "CHECKING", detail: "Asking the RDSA service on this computer…" });
    fetch(`${BASE}api/health`, { signal: controller.signal })
      .then(async (r) => {
        const body = (await r.json().catch(() => null)) as { status?: string } | null;
        // A development server answers 5xx for a service that is not running: no answer either.
        setState(
          r.ok && body?.status === "ok"
            ? { status: "PASS", detail: "The RDSA service on this computer answers." }
            : r.status >= 500
              ? { status: "FAIL", detail: `No answer from the RDSA service (HTTP ${r.status}). Start it with ./run.sh, then check again: your work in this tab stays.` }
              : { status: "FAIL", detail: `The RDSA service answered HTTP ${r.status}, not ok. Start it again with ./run.sh.` },
        );
      })
      .catch(() => {
        if (abort.current !== controller) return;
        setState(
          controller.signal.reason === "cancel"
            ? { status: "UNKNOWN", detail: "Check cancelled." }
            : { status: "FAIL", detail: "No answer from the RDSA service. Start it with ./run.sh, then check again: your work in this tab stays." },
        );
      })
      .finally(() => clearTimeout(timer));
  }, [timeoutMs]);
  const cancel = () => abort.current?.abort("cancel");
  useEffect(() => {
    run();
    return () => abort.current?.abort("cancel");
  }, [run]);
  return { ...state, run, cancel };
}

export function Capabilities() {
  const service = useServiceCheck();
  const checks: (Check & { checking?: boolean })[] = [
    { name: "This page", status: "PASS", detail: "Catalog, 3D views, assemblies and the Robot Designer's checks run here. Nothing is uploaded." },
    { name: "RDSA service", status: service.status === "CHECKING" ? "UNKNOWN" : service.status, detail: service.detail, checking: service.status === "CHECKING" },
    {
      name: "ROS 2, MCP and simulators",
      status: "UNKNOWN",
      detail: "A web page cannot see them, so nothing here claims they ran. On your computer, run:",
    },
  ];
  return (
    <section className="capabilities" aria-label="What works here">
      <h2>What works here</h2>
      <ul>
        {checks.map((c) => (
          <li key={c.name}>
            <span className={`status status-${c.status.toLowerCase()}`}>{c.checking ? "CHECKING" : c.status}</span>
            <span>
              <strong>{c.name}.</strong> {c.detail}
            </span>
            {c.name === "RDSA service" && !HOSTED && (
              <span className="capability-actions">
                {c.checking ? (
                  <button type="button" className="button small" onClick={service.cancel}>
                    <X aria-hidden /> Cancel
                  </button>
                ) : (
                  <button type="button" className="button small" onClick={service.run}>
                    <RotateCw aria-hidden /> Check again
                  </button>
                )}
              </span>
            )}
          </li>
        ))}
      </ul>
      <CopyCommand command={CAPABILITIES_COMMAND} label="Command that lists what RDSA can do on your computer" />
    </section>
  );
}

export interface StartPathsProps {
  onBrowse: () => void;
  onBuild: () => void;
  onDesign: () => void;
  /** A Robot Designer draft still in this tab. */
  draft?: { name: string; unsaved: boolean } | null;
}

export function StartPaths({ onBrowse, onBuild, onDesign, draft }: StartPathsProps) {
  const [folder, setFolder] = useState("");
  const [entry, setEntry] = useState("");
  return (
    <div className="start-guide">
      {draft && (
        <div className="start-resume" role="status">
          <span>
            Your draft <strong>{draft.name}</strong> is still in this tab{draft.unsaved ? ", with unsaved changes" : ""}.
          </span>
          <button type="button" className="button small primary" onClick={onDesign}>
            Resume it
          </button>
        </div>
      )}
      <ol className="start-paths" aria-label="Ways to start">
        <li>
          <h2>Browse and assemble</h2>
          <p>Pick an arm, a gripper and a base, look at them in 3D and download a ROS 2 package.</p>
          <div className="button-row">
            <button type="button" className="button primary" onClick={onBrowse}>
              Browse robots
            </button>
            <button type="button" className="button" onClick={onBuild}>
              Build an assembly
            </button>
          </div>
          <p className="start-where">
            Here: all of it. Building the package and <code>ros2 launch</code> in RViz need ROS 2 on your computer.
          </p>
        </li>
        <li>
          <h2>Create from geometry</h2>
          <p>Open a sample in the Robot Designer, or a definition or project of your own, and place links, joints, frames and masses.</p>
          <div className="button-row">
            <button type="button" className="button" onClick={onDesign}>
              Open the Robot Designer
            </button>
          </div>
          <p className="start-where">Here: editing and checks. Approving a draft and exporting it need RDSA on your computer (rdsa-mcp).</p>
        </li>
        <li>
          <h2>Inspect a description</h2>
          <p>Check a URDF, a ROS 2 package folder or a package ZIP on your computer. Nothing in it is run.</p>
          <div className="start-command-fields">
            <label className="field">
              <span className="field-label">Folder</span>
              <input value={folder} onChange={(e) => setFolder(e.target.value)} placeholder="~/robots/my arm" spellCheck={false} />
            </label>
            <label className="field">
              <span className="field-label">File or package in it</span>
              <input value={entry} onChange={(e) => setEntry(e.target.value)} placeholder="my_arm.urdf" spellCheck={false} />
            </label>
          </div>
          <CopyCommand command={inspectCommand(folder, entry)} label="Command that inspects the description" />
          <p className="start-where">
            Needs RDSA on your computer. An RDSA project ZIP opens in the Robot Designer instead.{" "}
            <a href={`${REPOSITORY}/blob/master/docs/getting-started.md`}>Walkthroughs</a>
          </p>
        </li>
      </ol>
    </div>
  );
}
