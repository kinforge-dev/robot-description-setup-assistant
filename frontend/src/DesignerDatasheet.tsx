/**
 * The datasheet review of the opened project (#420): every cited value, conflicting values side
 * by side with their citations, the claims that still need a decision or a measurement, and the
 * engineer's decisions, written as a file for the agent's apply_datasheet_decisions.
 *
 * The page changes nothing in the model here: the agent applies the file and checks every
 * decision again against the project's revision and review.
 */
import { FileDown, X } from "lucide-react";
import { useMemo, useState } from "react";
import {
  claims,
  decisionFile,
  mustSupersede,
  where,
  withDecisions,
  type ClaimReason,
  type DecisionDraft,
  type Entry,
  type Proposal,
  type Review,
} from "./datasheetReview";

interface Props {
  review: Review;
  projectId: string;
  component: string;
  revision: number;
  onWrite: (name: string, text: string, count: number) => void;
  onClose: () => void;
}

const REASONS: Record<ClaimReason, string> = {
  undecided: "not decided",
  in_conflict: "sources disagree",
  locator_failed: "quote not on the cited page",
  document_changed: "document changed: reconfirm",
  conditions_missing: "no conditions given",
  not_measured: "approved from a document, not measured",
};

const STATUS: Record<string, string> = {
  pending: "Pending",
  approved: "Approved",
  rejected: "Rejected",
  superseded: "Set aside",
  needs_reconfirmation: "Reconfirm",
};

function value(p: Proposal): string {
  if (typeof p.value === "number" && p.unit === "1")
    return `${Number(p.value.toPrecision(7))} (ratio)`;
  if (typeof p.value === "number")
    return `${Number(p.value.toPrecision(7))} ${p.unit ?? ""}`.trim();
  if (typeof p.value === "string") return p.value;
  return `${p.value.x.length} points (${p.value.x_unit} → ${p.value.y_unit})`;
}

function printed(p: Proposal): string {
  const o = p.original;
  if (o.text) return o.text;
  if (typeof o.value === "number")
    return `${o.value}${o.unit ? ` ${o.unit}` : ""}`;
  return "";
}

function conditions(p: Proposal): string {
  return Object.entries(p.conditions ?? {})
    .map(([k, c]) => `${k.replace(/_/g, " ")} ${c.original || c.value}`)
    .join(", ");
}

function Citation({
  entry,
  documents,
}: {
  entry: Entry;
  documents: Review["documents"];
}) {
  const p = entry.proposal;
  const doc = documents[p.locator.document];
  return (
    <div className="datasheet-citation">
      <div className="datasheet-value">
        <strong>{value(p)}</strong>
        {printed(p) && printed(p) !== value(p) && (
          <span className="designer-meta"> printed “{printed(p)}”</span>
        )}
      </div>
      <div className="designer-meta">
        {p.qualifier}
        {conditions(p) && ` · ${conditions(p)}`}
      </div>
      <div className="designer-meta">
        {doc?.name ?? p.locator.document}, {where(p.locator)} ·{" "}
        {p.extractor.name}
        {p.checks?.locator && (
          <span
            className={`datasheet-check ${p.checks.locator}`}
            title="Was the quote found on the cited page?"
          >
            {" "}
            quote {p.checks.locator.replace("_", " ")}
          </span>
        )}
      </div>
      {p.locator.quote && <blockquote>{p.locator.quote}</blockquote>}
    </div>
  );
}

export function DesignerDatasheet({
  review,
  projectId,
  component,
  revision,
  onWrite,
  onClose,
}: Props) {
  const [drafts, setDrafts] = useState<DecisionDraft[]>([]);
  const [by, setBy] = useState("");
  const [notes, setNotes] = useState<Record<string, string>>({});
  const shown = useMemo(
    () => withDecisions(review, drafts, by || "?"),
    [review, drafts, by],
  );
  const mine = shown.entries.filter((e) => e.proposal.component === component);
  const open = claims(shown, component);
  const byProperty = useMemo(() => {
    const groups = new Map<string, Entry[]>();
    for (const e of mine)
      groups.set(e.proposal.property, [
        ...(groups.get(e.proposal.property) ?? []),
        e,
      ]);
    return [...groups.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [mine]);
  const decided = new Map(drafts.map((d) => [d.proposal, d]));

  const decide = (id: string, action: "approve" | "reject") => {
    setDrafts((now) => {
      const rest = now.filter((d) => d.proposal !== id);
      const base = withDecisions(review, rest, by || "?");
      const supersedes = action === "approve" ? mustSupersede(base, id) : [];
      return [
        ...rest,
        { proposal: id, action, supersedes, note: notes[id] ?? "" },
      ];
    });
  };
  const undo = (id: string) =>
    setDrafts((now) => now.filter((d) => d.proposal !== id));
  const write = () => {
    const file = decisionFile(
      projectId,
      component,
      revision,
      review,
      by.trim(),
      drafts.map((d) => ({ ...d, note: notes[d.proposal] ?? d.note })),
    );
    onWrite(
      `${projectId}-r${revision}-datasheet.json`,
      `${JSON.stringify(file, null, 2)}\n`,
      drafts.length,
    );
  };
  const label = (id: string) => {
    const p = review.entries.find((e) => e.proposal.id === id)?.proposal;
    return p ? `${value(p)} (${where(p.locator)})` : id;
  };

  return (
    <section className="designer-datasheet" aria-label="Datasheet review">
      <div className="playground-head">
        <h3>
          Datasheet review{" "}
          <span className="designer-meta">
            cited values of {component}: none enters the model until it is
            approved
          </span>
        </h3>
        <div className="button-row">
          <label className="datasheet-by">
            Decided by{" "}
            <input
              value={by}
              onChange={(e) => setBy(e.target.value)}
              placeholder="your name"
              aria-label="Decided by"
            />
          </label>
          <button
            type="button"
            className="button small primary"
            onClick={write}
            disabled={!drafts.length || !by.trim()}
            title={
              !by.trim()
                ? "Say who decides first"
                : `Write the decisions for the agent's apply_datasheet_decisions, on revision ${revision}`
            }
          >
            <FileDown aria-hidden /> Write decisions
          </button>
          <button
            type="button"
            className="button small"
            onClick={onClose}
            aria-label="Close the datasheet review"
          >
            <X aria-hidden /> Close
          </button>
        </div>
      </div>
      {!mine.length ? (
        <p className="designer-meta">
          This project has no datasheet values for {component}. An agent adds
          them with import_datasheet or import_engineering_table.
        </p>
      ) : (
        <div className="datasheet-body">
          <div className="datasheet-properties">
            {byProperty.map(([property, group]) => {
              const conflicted = group.some((e) => e.conflicts.length);
              return (
                <article
                  key={property}
                  className={`datasheet-property${conflicted ? " conflict" : ""}`}
                  aria-label={property}
                >
                  <h4>
                    <code>{property}</code>
                    {conflicted && (
                      <span className="datasheet-flag">
                        {" "}
                        sources disagree: compare and choose
                      </span>
                    )}
                  </h4>
                  <div className="datasheet-sides">
                    {group.map((entry) => {
                      const id = entry.proposal.id;
                      const draft = decided.get(id);
                      return (
                        <div
                          key={id}
                          className={`datasheet-side status-${entry.status}`}
                        >
                          <span
                            className={`datasheet-status status-${entry.status}`}
                          >
                            {STATUS[entry.status]}
                            {draft ? " (here)" : ""}
                          </span>
                          <Citation
                            entry={entry}
                            documents={review.documents}
                          />
                          {draft?.supersedes?.length ? (
                            <p className="designer-meta">
                              Sets aside{" "}
                              {draft.supersedes.map(label).join(", ")}
                            </p>
                          ) : null}
                          <div className="datasheet-actions">
                            <input
                              className="datasheet-note"
                              value={notes[id] ?? ""}
                              onChange={(e) =>
                                setNotes((n) => ({
                                  ...n,
                                  [id]: e.target.value,
                                }))
                              }
                              placeholder="Note (why)"
                              aria-label={`Note on ${property} ${where(entry.proposal.locator)}`}
                            />
                            <div className="button-row">
                              {draft ? (
                                <button
                                  type="button"
                                  className="button small"
                                  onClick={() => undo(id)}
                                >
                                  Undo
                                </button>
                              ) : (
                                <>
                                  <button
                                    type="button"
                                    className="button small"
                                    onClick={() => decide(id, "approve")}
                                    disabled={
                                      entry.proposal.checks?.locator ===
                                        "fail" ||
                                      entry.status === "approved" ||
                                      entry.status === "needs_reconfirmation"
                                    }
                                    title={
                                      entry.proposal.checks?.locator === "fail"
                                        ? "The quote is not on the cited page: the agent submits it again with the right page"
                                        : "Approve this value"
                                    }
                                  >
                                    Approve
                                  </button>
                                  <button
                                    type="button"
                                    className="button small"
                                    onClick={() => decide(id, "reject")}
                                    disabled={entry.status === "rejected"}
                                  >
                                    Reject
                                  </button>
                                </>
                              )}
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </article>
              );
            })}
          </div>
          <aside className="datasheet-claims" aria-label="Open claims">
            <h4>Still needs a decision or a measurement</h4>
            {!open.length ? (
              <p className="designer-meta">
                Nothing: every value is decided and measured.
              </p>
            ) : (
              <ul>
                {open.map((c) => (
                  <li key={c.proposal}>
                    <code>{c.property}</code> {label(c.proposal)}:{" "}
                    <span className={`datasheet-reason ${c.reason}`}>
                      {REASONS[c.reason]}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <p className="designer-meta">
              Review step {review.sequence}, revision {revision}.{" "}
              {drafts.length} {drafts.length === 1 ? "decision" : "decisions"}{" "}
              here, not written yet.
            </p>
          </aside>
        </div>
      )}
    </section>
  );
}
