/**
 * Axis suggestions in the Robot Designer's joint inspector (#309). The engineer opens the
 * rdsa.axis-suggestions JSON that the MCP tool suggest_joint_axes returned, looks at the
 * candidates between the joint's two links, turns the child to a test angle without changing
 * anything, flips the direction, rejects a candidate or accepts it with their own answers. Only an
 * accepted candidate reaches the definition, as one step of the history, so undo takes it back.
 */
import { ArrowLeftRight, Check, Eye, FolderOpen, X } from "lucide-react";
import { useCallback, useMemo, useRef, useState } from "react";
import { accept, AxisError, forJoint, parseSuggestions, place, segment, type AxisCandidate, type AxisSuggestions } from "./axisCandidates";
import { parse, show, unitOf, type Units } from "./DesignerInspector";
import { findEntity } from "./designerModel";
import type { Joint, RobotDefinition, Vector3 } from "./robotDefinition";

/** The candidate whose motion is shown, at a test angle, with the direction it would have. */
export interface AxisTrial {
  joint: string;
  candidate: string;
  sign: 1 | -1;
  angle: number;
}

export interface AxisLine {
  id: string;
  from: Vector3;
  to: Vector3;
  kind: AxisCandidate["kind"];
  active: boolean;
}

/** The state the Designer keeps for the panel and the 3D view. */
export function useAxisCandidates(d: RobotDefinition | null, selected: string, commit: (label: string, next: RobotDefinition) => void) {
  const [suggestions, setSuggestions] = useState<AxisSuggestions | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [rejected, setRejected] = useState<ReadonlySet<string>>(() => new Set());
  const [trial, setTrial] = useState<AxisTrial | null>(null);

  const open = useCallback(async (file: File | undefined) => {
    if (!file) return;
    try {
      setSuggestions(parseSuggestions(await file.text()));
      setRejected(new Set());
      setTrial(null);
      setProblem(null);
    } catch (e) {
      if (!(e instanceof AxisError)) throw e;
      setProblem(`${e.diagnostic.code}: ${e.diagnostic.message}. ${e.diagnostic.next_action ?? ""}`);
    }
  }, []);

  const joint = d ? findEntity(d, selected) : null;
  const shown = trial && joint?.kind === "joint" && trial.joint === selected ? trial : null;
  const candidate = shown && suggestions?.candidates.find((c) => c.id === shown.candidate);
  const preview = useMemo(() => {
    if (!d || !shown || !candidate) return null;
    try {
      return place(d, shown.joint, candidate, shown.sign, (joint!.item as Joint).type === "continuous" ? "continuous" : "revolute");
    } catch {
      return null;
    }
  }, [d, shown, candidate, joint]);

  const lines = useMemo<AxisLine[]>(() => {
    if (!suggestions || joint?.kind !== "joint") return [];
    return forJoint(suggestions, joint.item as Joint)
      .filter((c) => !rejected.has(c.id))
      .map((c) => {
        const [from, to] = segment(suggestions, c);
        return { id: c.id, from, to, kind: c.kind, active: c.id === shown?.candidate };
      });
  }, [suggestions, joint, rejected, shown]);

  return {
    panel: {
      suggestions,
      problem,
      rejected,
      trial: shown,
      onOpen: open,
      onTrial: setTrial,
      onReject: (id: string) => {
        setRejected((r) => new Set([...r, id]));
        if (trial?.candidate === id) setTrial(null);
      },
      onRestore: () => setRejected(new Set()),
      onAccept: (next: RobotDefinition, label: string) => {
        setTrial(null);
        commit(label, next);
      },
    },
    preview: preview && shown ? { definition: preview, values: { [shown.joint]: shown.angle }, note: `Showing suggested axis ${shown.candidate} at a test angle; the definition is unchanged.` } : null,
    stop: () => setTrial(null),
    lines,
  };
}

export type AxisPanelProps = ReturnType<typeof useAxisCandidates>["panel"];

const KIND_TITLE: Record<AxisCandidate["kind"], string> = { revolute: "Turning axis", fixed: "Fixed fit", mount: "Mounting faces" };
const STATUS: Record<AxisCandidate["status"], string> = { suggested: "Suggested", needs_selection: "Choose one", fixed_evidence: "Fixed evidence" };

interface CardProps {
  d: RobotDefinition;
  joint: Joint;
  c: AxisCandidate;
  s: AxisSuggestions;
  units: Units;
  trial: AxisTrial | null;
  onTrial: (t: AxisTrial | null) => void;
  onReject: () => void;
  onAccept: (next: RobotDefinition, label: string) => void;
}

function CandidateCard({ d, joint, c, s, units, trial, onTrial, onReject, onAccept }: CardProps) {
  const movable = c.kind === "revolute";
  const mine = trial?.candidate === c.id ? trial : null;
  const [sign, setSign] = useState<1 | -1>(mine?.sign ?? 1);
  const [angleText, setAngleText] = useState(show(Math.PI / 4, "angle", units));
  const [type, setType] = useState<string>("");
  const [parent, setParent] = useState<string>(c.bodies.includes(joint.parent) ? joint.parent : "");
  const [zero, setZero] = useState(false);
  const [lower, setLower] = useState(joint.limit?.lower !== undefined ? show(joint.limit.lower, "angle", units) : "");
  const [upper, setUpper] = useState(joint.limit?.upper !== undefined ? show(joint.limit.upper, "angle", units) : "");
  const [problem, setProblem] = useState<string | null>(null);
  const angle = parse(angleText, "angle", units);
  // Below a nanometre or a microdegree, a difference is float error: shown as 0.
  const deg = (rad: number) => `${Math.abs(rad) < 1e-8 ? 0 : Number(((rad * 180) / Math.PI).toPrecision(2))}°`;
  const mm = (m: number) => `${Math.abs(m) < 1e-9 ? 0 : Number((m * 1000).toPrecision(3))} mm`;
  const types = movable ? ["revolute", "continuous", "fixed"] : ["fixed"];

  const flip = () => {
    const next = sign === 1 ? -1 : 1;
    setSign(next);
    if (mine) onTrial({ ...mine, sign: next });
  };
  const test = () => {
    if (mine) return onTrial(null);
    if (typeof angle === "number") onTrial({ joint: joint.id, candidate: c.id, sign, angle });
  };
  const confirm = () => {
    const number = (text: string) => (text.trim() === "" ? null : (parse(text, "angle", units) ?? null));
    const child = parent ? c.bodies.find((b) => b !== parent) ?? null : null;
    try {
      const next = accept(d, s, joint.id, c.id, {
        joint_type: type || null,
        parent: parent || null,
        child,
        sign,
        zero_at_reference: zero || null,
        lower: number(lower),
        upper: number(upper),
      });
      setProblem(null);
      onAccept(next, `place ${joint.name ?? joint.id} on suggested axis ${c.id}`);
    } catch (e) {
      if (!(e instanceof AxisError)) throw e;
      setProblem(`${e.diagnostic.message}. ${e.diagnostic.next_action ?? ""}`);
    }
  };

  return (
    <li className={`axis-card${mine ? " active" : ""}`} aria-label={`${KIND_TITLE[c.kind]} ${c.id}`}>
      <div className="axis-card-head">
        <strong>{KIND_TITLE[c.kind]}</strong>
        <span className={`axis-status ${c.status}`}>{STATUS[c.status]}</span>
      </div>
      <p className="field-meta">{c.reason}</p>
      <p className="field-meta">
        Evidence over {mm(c.support_m)}, {c.features.length} surfaces; apart by {deg(c.angle_error_rad)} and {mm(c.offset_error_m)}.
        {c.alternatives.length > 0 && ` ${c.alternatives.length} other axes fit these parts as well.`}
      </p>
      <details className="axis-features">
        <summary>Surfaces</summary>
        <ul>
          {c.features.map((f) => {
            const feature = s.features.find((x) => x.id === f);
            return (
              <li key={f}>
                <code>{f}</code>
                {feature?.radius_m ? ` r ${mm(feature.radius_m)}` : ""}
                {feature?.residual_m ? `, fit ${mm(feature.residual_m)}` : ""}
                {feature ? `, ${feature.source === "analytic" ? "from CAD" : "fitted to the mesh"}` : ""}
              </li>
            );
          })}
        </ul>
      </details>
      {movable && (
        <div className="placement-tools" role="toolbar" aria-label="Try the axis">
          <label className="axis-angle">
            Test angle{" "}
            <input aria-label="Test angle" value={angleText} onChange={(e) => setAngleText(e.target.value)} onBlur={() => mine && typeof angle === "number" && onTrial({ ...mine, angle })} inputMode="decimal" />{" "}
            {unitOf("angle", units)}
          </label>
          <button type="button" className="button small" aria-pressed={!!mine} disabled={typeof angle !== "number"} onClick={test}>
            <Eye aria-hidden /> {mine ? "Stop showing" : "Show motion"}
          </button>
          <button type="button" className="button small" onClick={flip} title="Reverse the direction: positive motion turns the other way">
            <ArrowLeftRight aria-hidden /> Flip ({sign > 0 ? "+" : "−"})
          </button>
        </div>
      )}
      <fieldset className="axis-answers">
        <legend>Your answers</legend>
        <label>
          Joint type{" "}
          <select aria-label="Joint type" value={type} onChange={(e) => setType(e.target.value)}>
            <option value="">Choose</option>
            {types.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
        </label>
        <label>
          Parent{" "}
          <select aria-label="Parent" value={parent} onChange={(e) => setParent(e.target.value)}>
            <option value="">Choose</option>
            {c.parent_options.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </label>
        <label className="axis-check">
          <input type="checkbox" checked={zero} onChange={(e) => setZero(e.target.checked)} /> The imported pose is this joint's zero
        </label>
        {type === "revolute" && (
          <div className="axis-limits">
            <label>
              Lower <input aria-label="Lower limit" value={lower} onChange={(e) => setLower(e.target.value)} inputMode="decimal" /> {unitOf("angle", units)}
            </label>
            <label>
              Upper <input aria-label="Upper limit" value={upper} onChange={(e) => setUpper(e.target.value)} inputMode="decimal" /> {unitOf("angle", units)}
            </label>
          </div>
        )}
        <p className="field-meta">Effort, speed and the limits are never taken from the geometry.</p>
      </fieldset>
      {problem && (
        <p className="field-error" role="alert">
          {problem}
        </p>
      )}
      <div className="placement-tools">
        <button type="button" className="button small primary" onClick={confirm}>
          <Check aria-hidden /> Accept
        </button>
        <button type="button" className="button small" onClick={onReject}>
          <X aria-hidden /> Reject
        </button>
      </div>
    </li>
  );
}

export function DesignerAxisCandidates({ definition: d, joint, units, ...p }: AxisPanelProps & { definition: RobotDefinition; joint: Joint; units: Units }) {
  const input = useRef<HTMLInputElement>(null);
  const s = p.suggestions;
  const here = s ? forJoint(s, joint) : [];
  const open = here.filter((c) => !p.rejected.has(c.id));
  const others = s ? s.candidates.length - here.length : 0;
  return (
    <section className="placement axis-candidates" aria-label="Axis suggestions">
      <div className="placement-head">
        <span className="field-label">Axis suggestions</span>
        <button type="button" className="button small" onClick={() => input.current?.click()}>
          <FolderOpen aria-hidden /> {s ? "Open other" : "Open suggestions"}
        </button>
        <input ref={input} type="file" accept=".json,application/json" hidden aria-label="Suggestions file" onChange={(e) => void p.onOpen(e.target.files?.[0]).then(() => (e.target.value = ""))} />
      </div>
      {p.problem && (
        <p className="field-error" role="alert">
          {p.problem}
        </p>
      )}
      {!s && <p className="field-meta">Open the JSON that the MCP tool suggest_joint_axes gave for this robot's meshes or CAD file. Without it, place the axis by hand above.</p>}
      {s && (
        <p className="field-meta">
          {here.length ? `${here.length} between ${joint.parent} and ${joint.child}` : `None between ${joint.parent} and ${joint.child}`}
          {others > 0 ? `, ${others} for other parts` : ""} · {s.algorithm}
        </p>
      )}
      {s && !here.length && (
        <ul className="axis-abstentions">
          {s.abstentions.map((a, i) => (
            <li key={i}>
              {a.message}. {a.next_action}
            </li>
          ))}
          {!s.abstentions.length && <li>Place the axis by hand above: two points, or a surface normal.</li>}
        </ul>
      )}
      {open.length > 0 && (
        <ul className="axis-list">
          {open.map((c) => (
            <CandidateCard key={c.id} d={d} joint={joint} c={c} s={s!} units={units} trial={p.trial} onTrial={p.onTrial} onReject={() => p.onReject(c.id)} onAccept={p.onAccept} />
          ))}
        </ul>
      )}
      {here.length > open.length && (
        <p className="field-meta">
          {here.length - open.length} rejected.{" "}
          <button type="button" className="link-button" onClick={p.onRestore}>
            Show again
          </button>
        </p>
      )}
    </section>
  );
}
