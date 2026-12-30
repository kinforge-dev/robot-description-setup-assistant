/**
 * Compare two revisions of a robot model in the Robot Designer (#313): the changes that
 * rdsa.changes found (#312), grouped by category, beside both revisions in 3D at the same joint
 * values, and the numbers of the selected change. Everything can be read without the 3D view:
 * the list and the details are text, and Text shows the whole result as text.
 *
 * The files stay in the browser. With the local service the page asks it for the comparison;
 * on the website, which has no service, it opens a comparison file that
 * `python3 -m rdsa.changes BEFORE.urdf AFTER.urdf > diff.json` wrote.
 */
import { ArrowLeft, Columns2, FileText, FolderOpen, Layers2, ListTree, PanelRight, RefreshCw, ScanSearch, Sparkles, SquareStack, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import type { URDFRobot } from "urdf-loader";
import beforeExample from "./compareExample/before.urdf?raw";
import afterExample from "./compareExample/after.urdf?raw";
import diffExample from "./compareExample/diff.json";
import { LoadError, loadRevision, release, styleRevision } from "./compareScene";
import { CompareViewport, type Layers, type Mode } from "./CompareViewport";
import {
  ambiguousNames,
  asText,
  configurations,
  counterpart,
  DiffError,
  flatRows,
  groupRows,
  parseDiff,
  posesOf,
  roleOf,
  showValue,
  summary,
  textOnly,
  toleranceOf,
  type AngleUnit,
  type LengthUnit,
  type ModelDiff,
  type Row,
} from "./modelDiff";
import { HOSTED } from "./site";

interface Revision {
  name: string;
  text: string;
}

type Units = { length: LengthUnit; angle: AngleUnit };

const NARROW = "(max-width: 900px)";
function useNarrow() {
  const [query] = useState(() => (typeof window.matchMedia === "function" ? window.matchMedia(NARROW) : null));
  const [narrow, setNarrow] = useState(!!query?.matches);
  useEffect(() => {
    if (!query) return;
    const change = () => setNarrow(query.matches);
    query.addEventListener?.("change", change);
    return () => query.removeEventListener?.("change", change);
  }, [query]);
  return narrow;
}

/** A side pane; on a narrow screen a drawer, as in the Designer. */
function Pane(props: { id: string; title: string; narrow: boolean; open: boolean; onClose: () => void; className: string; children: ReactNode }) {
  const { id, title, narrow, open, onClose, className, children } = props;
  if (narrow && !open) return null;
  return (
    <aside
      id={id}
      className={`${className}${narrow ? " drawer" : ""}`}
      aria-label={title}
      {...(narrow && { role: "dialog", "aria-modal": false })}
      onKeyDown={(e) => {
        if (narrow && e.key === "Escape") {
          e.stopPropagation();
          onClose();
        }
      }}
    >
      {narrow && (
        <div className="drawer-bar">
          <h3>{title}</h3>
          <button type="button" className="button small icon" onClick={onClose} aria-label={`Close ${title.toLowerCase()}`}>
            <X aria-hidden />
          </button>
        </div>
      )}
      {children}
    </aside>
  );
}

async function sha256(bytes: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", bytes as BufferSource);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** The mesh addresses a URDF names, read from its text; the 3D view parses it as XML. */
export function meshAddresses(text: string): string[] {
  const entities: Record<string, string> = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'" };
  const found = new Set<string>();
  for (const m of text.matchAll(/<mesh\b[^>]*?\bfilename\s*=\s*(?:"([^"]*)"|'([^']*)')/g))
    found.add((m[1] ?? m[2]).replace(/&(amp|lt|gt|quot|apos);/g, (_, e: string) => entities[e]));
  return [...found];
}

/** The sha256 of every mesh the URDF names whose file was given, by the address it uses. */
export async function meshDigests(text: string, meshes: ReadonlyMap<string, Uint8Array>): Promise<Record<string, string>> {
  const out: Record<string, string> = {};
  for (const address of meshAddresses(text)) {
    const bytes = meshes.get(address.split(/[\\/]/).pop() ?? "");
    if (bytes) out[address] = await sha256(bytes);
  }
  return out;
}

/** Asks the local service to compare two URDF texts. */
export async function compareOnService(
  before: string,
  after: string,
  meshes: ReadonlyMap<string, Uint8Array>,
  rename: Record<string, string>,
  fetchImpl: typeof fetch = fetch,
): Promise<ModelDiff> {
  const body = {
    before,
    after,
    before_meshes: await meshDigests(before, meshes),
    after_meshes: await meshDigests(after, meshes),
    rename,
  };
  const resp = await fetchImpl("/api/compare", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data: unknown = await resp.json().catch(() => null);
  if (!resp.ok) {
    const detail = (data as { detail?: { message?: string } | string } | null)?.detail;
    throw new DiffError(typeof detail === "string" ? detail : (detail?.message ?? `The service answered ${resp.status}.`));
  }
  return parseDiff(data);
}

type Loaded = { before: URDFRobot; after: URDFRobot; missing: string[] };

export function Compare({ onClose }: { onClose: () => void }) {
  const [before, setBefore] = useState<Revision | null>(null);
  const [after, setAfter] = useState<Revision | null>(null);
  const [meshes, setMeshes] = useState<Map<string, Uint8Array>>(() => new Map());
  const [diff, setDiff] = useState<ModelDiff | null>(null);
  const [rename, setRename] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState("");
  const [comparing, setComparing] = useState(false);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [loadState, setLoadState] = useState<"idle" | "loading" | "failed" | "cancelled">("idle");
  const [loadError, setLoadError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);
  const [mode, setMode] = useState<Mode>("overlay");
  const [layers, setLayers] = useState<Layers>({ visual: true, collision: false });
  const [configuration, setConfiguration] = useState("zero");
  const [units, setUnits] = useState<Units>({ length: "mm", angle: "deg" });
  const [asTextView, setAsTextView] = useState(false);
  const [drawer, setDrawer] = useState<null | "changes" | "details">(null);
  const [mismatch, setMismatch] = useState("");
  const narrow = useNarrow();
  const abortRef = useRef<AbortController | null>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const inputs = { before: useRef<HTMLInputElement>(null), after: useRef<HTMLInputElement>(null), meshes: useRef<HTMLInputElement>(null), diff: useRef<HTMLInputElement>(null) };

  // Both revisions in 3D, again whenever a file changes; the old ones are freed, a slow load
  // that is no longer wanted is cancelled.
  useEffect(() => {
    if (!before || !after) return;
    const controller = new AbortController();
    abortRef.current = controller;
    setLoadState("loading");
    setLoadError("");
    let made: Loaded | null = null;
    Promise.all([loadRevision(before.text, meshes, controller.signal), loadRevision(after.text, meshes, controller.signal)]).then(
      ([b, a]) => {
        if (controller.signal.aborted) {
          release(b.robot);
          release(a.robot);
          return;
        }
        styleRevision(b.robot, "before");
        styleRevision(a.robot, "after");
        made = { before: b.robot, after: a.robot, missing: [...new Set([...b.missing, ...a.missing])] };
        setLoaded(made);
        setLoadState("idle");
      },
      (e: unknown) => {
        if ((e as Error).name === "AbortError") return;
        setLoadState("failed");
        setLoadError(e instanceof LoadError ? e.message : `The 3D view could not be made: ${(e as Error).message}`);
      },
    );
    return () => {
      controller.abort();
      if (made) {
        release(made.before);
        release(made.after);
      }
      setLoaded(null);
    };
  }, [before, after, meshes, attempt]);

  const cancelLoad = () => {
    abortRef.current?.abort();
    setLoadState("cancelled");
  };

  // A comparison that is not of these files says so.
  useEffect(() => {
    let current = true;
    if (!diff || !before || !after) {
      setMismatch("");
      return;
    }
    const enc = new TextEncoder();
    void Promise.all([sha256(enc.encode(before.text)), sha256(enc.encode(after.text))]).then(([b, a]) => {
      if (!current) return;
      const wrong = [diff.before.urdf_sha256 && diff.before.urdf_sha256 !== b ? before.name : null, diff.after.urdf_sha256 && diff.after.urdf_sha256 !== a ? after.name : null].filter(Boolean);
      setMismatch(wrong.length ? `This comparison was made of other files than ${wrong.join(" and ")}: what it says may not be what you see.` : "");
    });
    return () => {
      current = false;
    };
  }, [diff, before, after]);

  const groups = useMemo(() => (diff ? groupRows(diff) : []), [diff]);
  const rows = useMemo(() => flatRows(groups), [groups]);
  const unsure = useMemo(() => (diff ? ambiguousNames(diff) : { before: new Set<string>(), after: new Set<string>() }), [diff]);
  const configs = useMemo(() => (diff ? configurations(diff) : [{ name: "zero", joints: {} }]), [diff]);
  const joints = configs.find((c) => c.name === configuration)?.joints ?? configs[0].joints;
  const row = rows.find((r) => r.key === selected) ?? null;

  // The layers the user chose, while a selected change shows others.
  const chosenLayers = useRef<Layers | null>(null);
  const select = (r: Row | null) => {
    setSelected(r?.key ?? null);
    // A collision change is seen with the visual geometry out of the way, and the other way round.
    const role = r ? roleOf(r.change) : null;
    const want: Layers | null = role === "collision" ? { visual: false, collision: true } : role === "visual" ? { visual: true, collision: false } : null;
    if (want) {
      chosenLayers.current ??= layers;
      setLayers(want);
    } else if (chosenLayers.current) {
      setLayers(chosenLayers.current);
      chosenLayers.current = null;
    }
  };
  const chooseLayers = (next: Layers) => {
    chosenLayers.current = null;
    setLayers(next);
  };

  const readText = async (file: File | undefined): Promise<Revision | null> => (file ? { name: file.name, text: await file.text() } : null);

  const runCompare = async (b: Revision, a: Revision, m: ReadonlyMap<string, Uint8Array>, r: Record<string, string>) => {
    if (HOSTED) {
      setNotice("The website has no service to compare with: open a comparison file that python3 -m rdsa.changes wrote.");
      return;
    }
    setComparing(true);
    try {
      const found = await compareOnService(b.text, a.text, m, r);
      setDiff(found);
      setSelected(null);
      setConfiguration(configurations(found)[0].name);
      setNotice(`Compared ${b.name} with ${a.name}: ${found.status}.`);
    } catch (e) {
      setNotice(e instanceof DiffError ? e.message : "The local service could not be reached. Open a comparison file instead, or start rdsa.");
    } finally {
      setComparing(false);
    }
  };

  // The latest of both, also when two files are opened before the page renders again.
  const latest = useRef<{ before: Revision | null; after: Revision | null }>({ before, after });
  const onRevision = async (side: "before" | "after", file: File | undefined) => {
    const r = await readText(file);
    if (!r) return;
    latest.current = { ...latest.current, [side]: r };
    const { before: b, after: a } = latest.current;
    if (side === "before") setBefore(r);
    else setAfter(r);
    setDiff(null);
    setRename({});
    if (b && a) void runCompare(b, a, meshes, {});
  };

  const onMeshes = async (files: FileList | null) => {
    if (!files?.length) return;
    const next = new Map(meshes);
    for (const f of Array.from(files)) next.set(f.name, new Uint8Array(await f.arrayBuffer()));
    setMeshes(next);
    if (before && after && !HOSTED) void runCompare(before, after, next, rename);
  };

  const onDiffFile = async (file: File | undefined) => {
    if (!file) return;
    try {
      const found = parseDiff(JSON.parse(await file.text()));
      setDiff(found);
      setSelected(null);
      setConfiguration(configurations(found)[0].name);
      setNotice(`Opened the comparison ${file.name}.`);
    } catch (e) {
      setNotice(e instanceof DiffError ? e.message : "This file is not JSON.");
    }
  };

  const openExample = () => {
    latest.current = { before: { name: "before.urdf", text: beforeExample }, after: { name: "after.urdf", text: afterExample } };
    setBefore(latest.current.before);
    setAfter(latest.current.after);
    setMeshes(new Map());
    setRename({});
    const found = parseDiff(diffExample);
    setDiff(found);
    setConfiguration("zero");
    setSelected(null);
    setNotice("The example: a gripper adapter 15 mm longer, and the palm without its collision box.");
  };

  const pair = (from: string, to: string) => {
    if (!before || !after) return;
    const next = { ...rename, [from]: to };
    setRename(next);
    void runCompare(before, after, meshes, next);
  };

  const onListKey = (e: KeyboardEvent, index: number) => {
    const move = (to: number) => {
      const target = rows[Math.max(0, Math.min(rows.length - 1, to))];
      if (!target) return;
      select(target);
      setTimeout(() => listRef.current?.querySelector<HTMLElement>(`[data-key="${target.key}"]`)?.focus());
    };
    if (e.key === "ArrowDown") move(index + 1);
    else if (e.key === "ArrowUp") move(index - 1);
    else if (e.key === "Home") move(0);
    else if (e.key === "End") move(rows.length - 1);
    else if (e.key === "Escape" && !narrow) select(null);
    else if (e.key === "Enter" && narrow) setDrawer("details");
    else return;
    e.preventDefault();
  };

  const pickers = (
    <>
      <input ref={inputs.before} type="file" accept=".urdf,.xml,text/xml" hidden onChange={(e) => void onRevision("before", e.target.files?.[0]).then(() => (e.target.value = ""))} />
      <input ref={inputs.after} type="file" accept=".urdf,.xml,text/xml" hidden onChange={(e) => void onRevision("after", e.target.files?.[0]).then(() => (e.target.value = ""))} />
      <input ref={inputs.meshes} type="file" accept=".stl,.obj" multiple hidden onChange={(e) => void onMeshes(e.target.files).then(() => (e.target.value = ""))} />
      <input ref={inputs.diff} type="file" accept=".json,application/json" hidden onChange={(e) => void onDiffFile(e.target.files?.[0]).then(() => (e.target.value = ""))} />
    </>
  );

  const fileButtons = (
    <>
      <button type="button" className="button small" onClick={() => inputs.before.current?.click()} title="The baseline URDF">
        <FolderOpen aria-hidden /> {before ? `Before: ${before.name}` : "Before…"}
      </button>
      <button type="button" className="button small" onClick={() => inputs.after.current?.click()} title="The candidate URDF">
        <FolderOpen aria-hidden /> {after ? `After: ${after.name}` : "After…"}
      </button>
      <button type="button" className="button small" onClick={() => inputs.meshes.current?.click()} title="STL or OBJ files the URDFs name, matched by file name">
        <SquareStack aria-hidden /> Meshes{meshes.size ? ` (${meshes.size})` : "…"}
      </button>
      <button type="button" className="button small" onClick={() => inputs.diff.current?.click()} title="A model-diff JSON that python3 -m rdsa.changes wrote">
        <FileText aria-hidden /> Comparison file…
      </button>
    </>
  );

  if (!before || !after) {
    return (
      <div className="designer designer-empty">
        <div className="designer-welcome">
          <h2>Compare revisions</h2>
          <p>
            Open two URDF revisions of one robot to see what changed mechanically, in 3D at the same joint values and as numbers.
            The files stay in this browser{HOSTED ? "" : "; the local service compares them"}.
          </p>
          {HOSTED && (
            <p>
              The website has no service: also open the comparison that <code>python3 -m rdsa.changes BEFORE.urdf AFTER.urdf &gt; diff.json</code> wrote.
            </p>
          )}
          <div className="button-row">
            <button type="button" className="button primary" onClick={openExample}>
              <Sparkles aria-hidden /> Open the example
            </button>
            {fileButtons}
            <button type="button" className="button" onClick={onClose}>
              <ArrowLeft aria-hidden /> Back to the Designer
            </button>
          </div>
          {notice && (
            <p className="notice" role="status">
              {notice}
            </p>
          )}
          {pickers}
        </div>
      </div>
    );
  }

  const change = row?.change ?? null;
  const showUnit = (v: unknown, unit: string | null | undefined) => showValue(v, unit, units);
  const impacts = diff && change ? posesOf(diff, change) : [];
  const onlyText = diff ? textOnly(diff) : false;
  const viewNote =
    loadState === "loading"
      ? "Loading both revisions…"
      : onlyText
        ? "Only the text changed: the two revisions are the same robot, so nothing is marked."
        : row?.ambiguous
          ? "Not overlaid: this pairing is a guess. Pair them in the details to compare them."
          : !diff
            ? comparing
              ? "Comparing…"
              : "No comparison yet: the view shows both revisions without marking changes."
            : null;

  const list = (
    <Pane id="compare-changes" title="Changes" narrow={narrow} open={drawer === "changes"} onClose={() => setDrawer(null)} className="designer-tree compare-list">
      {!diff ? (
        <p className="compare-empty">{comparing ? "Comparing…" : HOSTED ? "Open a comparison file to list the changes." : "No comparison yet."}</p>
      ) : (
        <>
          <p className={`compare-status ${diff.status}`}>
            <strong>{diff.status === "equivalent" ? "Equivalent" : diff.status === "changed" ? "Changed" : "Unknown"}</strong>
            {!diff.complete && " · incomplete: something could not be compared"}
            {" · "}
            {diff.changes.length} {diff.changes.length === 1 ? "change" : "changes"}
          </p>
          {rows.length === 0 && <p className="compare-empty">No change at all.</p>}
          <ul className="compare-rows" role="listbox" aria-label="Changes by category" ref={listRef}>
            {groups.map((g) => (
              <li key={g.category} role="presentation" className="compare-group">
                <h4 id={`group-${g.category}`} title={g.note}>
                  {g.title} ({g.rows.length})
                </h4>
                <ul role="group" aria-labelledby={`group-${g.category}`}>
                  {g.rows.map((r) => {
                    const index = rows.indexOf(r);
                    const on = r.key === selected;
                    const focusable = on || (!selected && index === 0);
                    return (
                      <li
                        key={r.key}
                        role="option"
                        aria-selected={on}
                        data-key={r.key}
                        tabIndex={focusable ? 0 : -1}
                        className={`compare-row ${r.change.category}${on ? " selected" : ""}`}
                        onClick={() => {
                          select(r);
                          if (narrow) setDrawer(null);
                        }}
                        onKeyDown={(e) => onListKey(e, index)}
                      >
                        <span className="compare-row-text">{summary(r.change)}</span>
                        <span className="tree-badges">
                          <code className="diagnostic-code">{r.change.code}</code>
                          {r.ambiguous && <span className="badge warn">pairing uncertain</span>}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              </li>
            ))}
          </ul>
          {diff.diagnostics.length > 0 && (
            <div className="compare-notes">
              <h4>Notes</h4>
              <ul>
                {diff.diagnostics.map((d, i) => {
                  const candidate = Array.isArray(d.observed) && typeof d.observed[0] === "string" ? (d.observed[0] as string) : null;
                  return (
                    <li key={i}>
                      <code className="diagnostic-code">{d.code}</code> {d.message}
                      {d.code === "LINK_MATCH_UNCERTAIN" && d.entity && candidate && !HOSTED && (
                        <>
                          {" "}
                          <button type="button" className="link-button" onClick={() => pair(d.entity!, candidate)}>
                            Compare {d.entity} as {candidate}
                          </button>
                        </>
                      )}
                    </li>
                  );
                })}
              </ul>
            </div>
          )}
        </>
      )}
    </Pane>
  );

  const details = (
    <Pane id="compare-details" title="Details" narrow={narrow} open={drawer === "details"} onClose={() => setDrawer(null)} className="designer-inspector compare-details">
      <div className="inspector-body">
        {!change ? (
          <p className="compare-empty">{diff ? "Select a change to see its numbers and where it is." : "The numbers of a change show here."}</p>
        ) : (
          <>
            <h3>{change.message}</h3>
            <p className="inspector-id">
              <code>{change.code}</code> · {change.category} · affects {change.affects.join(", ") || "nothing"}
            </p>
            <dl className="compare-values">
              <dt>{change.kind}</dt>
              <dd>
                <code>{change.entity}</code>
                {change.renamed_to && (
                  <>
                    {" "}
                    → <code>{change.renamed_to}</code>
                  </>
                )}
              </dd>
              {change.role && (
                <>
                  <dt>Geometry</dt>
                  <dd>{change.role}</dd>
                </>
              )}
              {change.field && (
                <>
                  <dt>Field</dt>
                  <dd>
                    <code>{change.field}</code>
                  </dd>
                </>
              )}
              <dt>Before</dt>
              <dd className="mono">{showUnit(change.before, change.unit)}</dd>
              <dt>After</dt>
              <dd className="mono">{showUnit(change.after, change.unit)}</dd>
              {change.delta !== null && change.delta !== undefined && (
                <>
                  <dt>Change</dt>
                  <dd className="mono">{showUnit(change.delta, change.unit)}</dd>
                </>
              )}
              {diff && toleranceOf(diff, change.unit, units) && (
                <>
                  <dt>Tolerance</dt>
                  <dd className="mono">{toleranceOf(diff, change.unit, units)}</dd>
                </>
              )}
            </dl>
            {row?.ambiguous && <p className="field-error">Not overlaid: which part of the other revision this is, is a guess. Pair them under Notes to compare them.</p>}
            {impacts.length > 0 && (
              <div className="compare-poses">
                <h4>Frames it moves</h4>
                <table>
                  <thead>
                    <tr>
                      <th scope="col">Pose</th>
                      <th scope="col">Frame</th>
                      <th scope="col">Moved</th>
                      <th scope="col">Turned</th>
                    </tr>
                  </thead>
                  <tbody>
                    {impacts.map((p) => (
                      <tr key={`${p.configuration}|${p.frame}`} className={p.configuration === configuration ? "current" : ""}>
                        <td>{p.configuration}</td>
                        <td>
                          <code>{p.frame}</code>
                          {p.relative_to && <span className="field-meta"> in {p.relative_to}: {showUnit(p.relative_delta_xyz_m, "m")}</span>}
                        </td>
                        <td className="mono">{showUnit(p.distance_m, "m")}</td>
                        <td className="mono">{showUnit(p.angle_rad, "rad")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="field-meta">
                  Joint values (q) of {configuration}:{" "}
                  {Object.keys(joints).length ? Object.entries(joints).map(([j, v]) => `${j} = ${v}`).join(", ") : "every joint at 0"}.
                </p>
              </div>
            )}
          </>
        )}
        <div className="inspector-units">
          <label>
            Length{" "}
            <select value={units.length} onChange={(e) => setUnits({ ...units, length: e.target.value as LengthUnit })}>
              <option value="mm">mm</option>
              <option value="m">m</option>
            </select>
          </label>
          <label>
            Angle{" "}
            <select value={units.angle} onChange={(e) => setUnits({ ...units, angle: e.target.value as AngleUnit })}>
              <option value="deg">deg</option>
              <option value="rad">rad</option>
            </select>
          </label>
        </div>
      </div>
    </Pane>
  );

  return (
    <div className="designer compare">
      <div className="designer-bar">
        <div className="designer-title">
          <h2>Compare revisions</h2>
          <span className="designer-meta">
            {before.name} → {after.name}
          </span>
        </div>
        <div className="button-row" role="toolbar" aria-label="Comparison">
          {narrow && (
            <>
              <button type="button" className="button small" aria-expanded={drawer === "changes"} aria-controls="compare-changes" onClick={() => setDrawer("changes")}>
                <ListTree aria-hidden /> Changes
              </button>
              <button type="button" className="button small" aria-expanded={drawer === "details"} aria-controls="compare-details" onClick={() => setDrawer("details")}>
                <PanelRight aria-hidden /> Details
              </button>
            </>
          )}
          {fileButtons}
          <div className="segmented small" role="radiogroup" aria-label="How both are shown">
            {(
              [
                ["overlay", Layers2, "Overlay"],
                ["split", Columns2, "Split"],
                ["isolate", ScanSearch, "Isolate"],
              ] as const
            ).map(([m, Icon, label]) => (
              <button key={m} type="button" role="radio" aria-checked={mode === m} className={mode === m ? "active" : ""} onClick={() => setMode(m)}>
                <Icon aria-hidden /> {label}
              </button>
            ))}
          </div>
          <label className="designer-profile">
            <input type="checkbox" checked={layers.visual} onChange={(e) => chooseLayers({ ...layers, visual: e.target.checked })} /> Visual
          </label>
          <label className="designer-profile">
            <input type="checkbox" checked={layers.collision} onChange={(e) => chooseLayers({ ...layers, collision: e.target.checked })} /> Collision
          </label>
          <label className="designer-profile">
            Pose{" "}
            <select value={configuration} onChange={(e) => setConfiguration(e.target.value)}>
              {configs.map((c) => (
                <option key={c.name} value={c.name}>
                  {c.name}
                </option>
              ))}
            </select>
          </label>
          <button type="button" className="button small" aria-pressed={asTextView} onClick={() => setAsTextView((on) => !on)} disabled={!diff}>
            <FileText aria-hidden /> Text
          </button>
          <button type="button" className="button small" onClick={onClose}>
            <ArrowLeft aria-hidden /> Designer
          </button>
          {pickers}
        </div>
      </div>
      {(notice || mismatch || loaded?.missing.length) && (
        <p className="designer-notice" role="status">
          {[notice, mismatch, loaded?.missing.length ? `${loaded.missing.length} mesh ${loaded.missing.length === 1 ? "file is" : "files are"} not drawn: open them with Meshes (${loaded.missing.slice(0, 3).join(", ")}${loaded.missing.length > 3 ? ", …" : ""}).` : ""]
            .filter(Boolean)
            .join(" ")}
        </p>
      )}
      <div className="designer-main">
        {list}
        {asTextView && diff ? (
          <section className="compare-text" aria-label="The comparison as text">
            <pre>{asText(diff, units)}</pre>
          </section>
        ) : loadState === "failed" || loadState === "cancelled" ? (
          <section className="designer-viewport compare-failed" aria-label="3D comparison">
            <div className="designer-welcome">
              <p role="alert">{loadState === "cancelled" ? "Loading was cancelled." : loadError}</p>
              <p>The list and the details still work. Open another file, or try again.</p>
              <div className="button-row">
                <button type="button" className="button" onClick={() => setAttempt((n) => n + 1)}>
                  <RefreshCw aria-hidden /> Try again
                </button>
                {fileButtons}
              </div>
            </div>
          </section>
        ) : (
          <>
            <CompareViewport
              before={loaded?.before ?? null}
              after={loaded?.after ?? null}
              diff={diff}
              change={change}
              ambiguous={!!row?.ambiguous}
              unsure={unsure}
              counterpart={(name) => (diff ? counterpart(diff, name) : name)}
              mode={mode}
              layers={layers}
              joints={joints}
              configuration={configuration}
              note={viewNote}
              noteAction={
                loadState === "loading" && (
                  <button type="button" className="button small" onClick={cancelLoad}>
                    Cancel loading
                  </button>
                )
              }
            />
          </>
        )}
        {details}
      </div>
    </div>
  );
}
