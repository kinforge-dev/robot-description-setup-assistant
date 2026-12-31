/**
 * Samples to start from and the problem report of the Robot Designer (#332).
 */
import { useState } from "react";
import { Dialog } from "./DesignerDialog";
import type { Finding } from "./designerModel";
import { issueReport } from "./issueReport";
import type { RobotDefinition } from "./robotDefinition";
import { SAMPLE_LICENSE, SAMPLES, type Sample } from "./samples";
import { HOSTED, REPOSITORY, VERSION } from "./site";

export function SampleList({ onOpen }: { onOpen: (sample: Sample) => void }) {
  return (
    <section className="designer-samples" aria-label="Samples">
      <h3>Samples</h3>
      <ul>
        {SAMPLES.map((s) => (
          <li key={s.id}>
            <div>
              <strong>{s.title}</strong>
              <p>{s.summary}</p>
              <p className="designer-meta">
                On purpose: <span className="mono">{s.known.code}</span>. {s.known.fix}
              </p>
            </div>
            <button type="button" className="button small" onClick={() => onOpen(s)} aria-label={`Open the sample ${s.title}`}>
              Open
            </button>
          </li>
        ))}
      </ul>
      <p className="designer-meta">{SAMPLE_LICENSE} No account, nothing to download first.</p>
    </section>
  );
}

export function ReportDialog({
  definition,
  findings,
  onClose,
  onSave,
}: {
  definition: RobotDefinition;
  findings: Finding[];
  onClose: () => void;
  onSave: (text: string) => void;
}) {
  const [note, setNote] = useState("");
  const report = issueReport({
    definition,
    diagnostics: findings.map((f) => ({ code: f.code, level: f.level, path: f.path })),
    app: { version: VERSION, mode: HOSTED ? "hosted" : "local", view: "designer" },
    note,
  });
  const text = `${JSON.stringify(report, null, 2)}\n`;
  return (
    <Dialog
      title="Report a problem"
      onClose={onClose}
      actions={
        <>
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="button primary" onClick={() => onSave(text)}>
            Save the report
          </button>
        </>
      }
    >
      <p>
        This is all the report holds: the shape of the component and the codes of its diagnostics. Ids, names, notes, sources, file names, numbers and meshes are
        left out. Nothing is sent: save it, read it, and attach it to a{" "}
        <a href={`${REPOSITORY}/issues/new/choose`} target="_blank" rel="noreferrer">
          new issue
        </a>{" "}
        if you want to.
      </p>
      <label className="field">
        <span className="field-label">What happened (optional, included as you write it)</span>
        <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={3} />
      </label>
      <pre className="report-preview" aria-label="Report as it will be saved">
        {text}
      </pre>
    </Dialog>
  );
}
