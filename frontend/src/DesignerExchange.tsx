/**
 * The Robot Designer's side of handing a draft to and from an agent (#304): the agent's questions
 * with their answers, files to relink, and the choice when a newer revision of the draft comes in.
 * All of it works on files the user picks; nothing is sent anywhere.
 */
import { CircleCheck, CircleHelp, GitMerge, Link2 } from "lucide-react";
import { useRef, useState } from "react";
import { Dialog } from "./DesignerDialog";
import {
  canonical,
  questionsOf,
  traceKey,
  type Conflict,
  type MissingAsset,
  type ProjectOrigin,
  type Question,
  type Rebase,
  type Relink,
} from "./draftExchange";
import type { RobotDefinition } from "./robotDefinition";

const brief = (value: unknown) => {
  const text = value === undefined ? "removed" : canonical(value);
  return text.length > 90 ? `${text.slice(0, 87)}...` : text;
};

/** The questions the draft had at its revision: open, or answered here, with the answer's source. */
export function AgentQuestions({
  origin,
  d,
  profile,
  onReveal,
  onSource,
}: {
  origin: ProjectOrigin;
  d: RobotDefinition;
  profile: string;
  onReveal: (q: Question) => void;
  onSource: (key: string, source: string) => void;
}) {
  const open = new Set(questionsOf(origin.component, d, profile).map((q) => `${q.code} ${q.path}`));
  if (!origin.questions.length)
    return (
      <div className="diagnostic-group exchange">
        <h4>Questions from revision {origin.revision}</h4>
        <p>The draft asked nothing for the {profile} profile at that revision.</p>
      </div>
    );
  return (
    <div className="diagnostic-group exchange">
      <h4>
        Questions from revision {origin.revision} ({origin.questions.filter((q) => !open.has(`${q.code} ${q.path}`)).length} of {origin.questions.length} answered)
      </h4>
      <ul>
        {origin.questions.map((q) => {
          const done = !open.has(`${q.code} ${q.path}`);
          const key = traceKey(q);
          const trace = key ? d.provenance?.[key] : undefined;
          return (
            <li key={`${q.code} ${q.path}`} className={done ? "answered" : "open"}>
              <button type="button" className="diagnostic" onClick={() => onReveal(q)} disabled={!q.at}>
                <span className="diagnostic-code">
                  {done ? <CircleCheck aria-hidden size={14} /> : <CircleHelp aria-hidden size={14} />} {done ? "Answered" : "Open"}
                </span>
                <span>{q.message}</span>
                <span className="diagnostic-next mono">{q.path}</span>
              </button>
              {done && key && trace && (
                <label className="answer-source">
                  Source of the answer
                  <input
                    type="text"
                    defaultValue={trace.source ?? ""}
                    key={`${key}:${trace.source ?? ""}`}
                    placeholder="A drawing, datasheet or measurement"
                    onBlur={(e) => e.target.value.trim() !== (trace.source ?? "") && onSource(key, e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
                  />
                </label>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** Mesh files the draft names and this page has no bytes of. A file is used only once picked. */
export function MissingFiles({
  missing,
  relinked,
  onPick,
}: {
  missing: MissingAsset[];
  relinked: Record<string, Relink["status"]>;
  onPick: (asset: MissingAsset, file: File) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [target, setTarget] = useState<MissingAsset | null>(null);
  const shown = Object.keys(relinked).length > 0;
  if (!missing.length && !shown) return null;
  return (
    <div className="diagnostic-group exchange">
      <h4>Files to relink ({missing.length})</h4>
      <ul>
        {missing.map((m) => (
          <li key={m.path} className="relink">
            <span className="mono">{m.path}</span>
            <span className="designer-meta">
              {m.links.join(", ")} · {m.record ? `recorded ${m.record.sha256.slice(0, 12)}…` : "no record of its contents"}
            </span>
            <button
              type="button"
              className="button small"
              onClick={() => {
                setTarget(m);
                input.current?.click();
              }}
            >
              <Link2 aria-hidden /> Relink
            </button>
          </li>
        ))}
        {Object.entries(relinked).map(([path, status]) => (
          <li key={path} className="relink done">
            <span className="mono">{path}</span>
            <span className="designer-meta">{status === "match" ? "relinked, the same file as recorded" : "relinked for viewing; not the recorded file"}</span>
          </li>
        ))}
      </ul>
      <input
        ref={input}
        type="file"
        hidden
        aria-label="File to relink"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file && target) onPick(target, file);
          e.target.value = "";
        }}
      />
    </div>
  );
}

/** A picked file that is not the one the project recorded: used only after a yes. */
export function RelinkDialog({ asset, result, onUse, onClose }: { asset: MissingAsset; result: Relink; onUse: () => void; onClose: () => void }) {
  return (
    <Dialog
      title={`Use this file for ${asset.path}?`}
      onClose={onClose}
      actions={
        <>
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="button primary" onClick={onUse}>
            Use it to view only
          </button>
        </>
      }
    >
      {result.status === "differs" ? (
        <p>
          Its contents differ from the file the project recorded (SHA-256 <code>{result.expected.slice(0, 16)}…</code>, this one{" "}
          <code>{result.observed.slice(0, 16)}…</code>). It is drawn here only: it does not go into the project or the change file.
        </p>
      ) : (
        <p>The project has no record of this file's contents, so this page cannot tell whether it is the right one. It is drawn here only.</p>
      )}
    </Dialog>
  );
}

export type Incoming =
  | { kind: "newer"; origin: ProjectOrigin; theirs: RobotDefinition; result: Rebase }
  | { kind: "older"; origin: ProjectOrigin; theirs: RobotDefinition };

/** Another revision of the draft I am editing. Nothing is applied until every conflict has a side. */
export function IncomingDialog({
  incoming,
  current,
  error = "",
  onMerge,
  onReplace,
  onClose,
}: {
  incoming: Incoming;
  current: ProjectOrigin;
  /** Why the last merge was refused; my work is kept as it was. */
  error?: string;
  onMerge: (choices: Record<string, "mine" | "theirs">) => void;
  onReplace: () => void;
  onClose: () => void;
}) {
  const [choices, setChoices] = useState<Record<string, "mine" | "theirs">>({});
  if (incoming.kind === "older")
    return (
      <Dialog
        title={`This file is revision ${incoming.origin.revision}, not newer than your revision ${current.revision}`}
        onClose={onClose}
        actions={
          <>
            <button type="button" className="button primary" onClick={onClose}>
              Keep my work
            </button>
            <button type="button" className="button danger" onClick={onReplace}>
              Open revision {incoming.origin.revision} and drop my changes
            </button>
          </>
        }
      >
        <p>Your unsaved changes are on revision {current.revision}. An older export would take them away, so it is not opened unless you say so.</p>
      </Dialog>
    );
  const { result } = incoming;
  const pending = result.conflicts.filter((c) => !choices[c.key]).length;
  return (
    <Dialog
      title={`Revision ${incoming.origin.revision} is newer than your revision ${current.revision}`}
      onClose={onClose}
      actions={
        <>
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="button" onClick={onReplace}>
            Open it without my changes
          </button>
          <button type="button" className="button primary" disabled={pending > 0} onClick={() => onMerge(choices)} title={pending ? "Choose a side for every conflict first" : undefined}>
            <GitMerge aria-hidden /> Make my changes again on it
          </button>
        </>
      }
    >
      <p>
        {result.kept.length} of your changes touch nothing the newer revision changed and are kept.
        {result.conflicts.length > 0 ? ` ${result.conflicts.length} changed on both sides: choose which one stays.` : " Nothing conflicts."}
      </p>
      {error && (
        <p className="notice" role="alert">
          {error} Your work is as it was.
        </p>
      )}
      {result.conflicts.length > 0 && (
        <ul className="conflicts">
          {result.conflicts.map((c: Conflict) => (
            <li key={c.key}>
              <fieldset>
                <legend className="mono">{c.key}</legend>
                <label>
                  <input type="radio" name={c.key} checked={choices[c.key] === "mine"} onChange={() => setChoices({ ...choices, [c.key]: "mine" })} /> Mine:{" "}
                  <code>{c.restore ? `keep ${c.restore.item.id as string}: ${brief(c.restore.item)}` : brief(c.mine[c.mine.length - 1]?.value)}</code>
                </label>
                <label>
                  <input type="radio" name={c.key} checked={choices[c.key] === "theirs"} onChange={() => setChoices({ ...choices, [c.key]: "theirs" })} /> Revision{" "}
                  {incoming.origin.revision}: <code>{brief(c.theirs[c.theirs.length - 1]?.value)}</code>
                </label>
              </fieldset>
            </li>
          ))}
        </ul>
      )}
    </Dialog>
  );
}
