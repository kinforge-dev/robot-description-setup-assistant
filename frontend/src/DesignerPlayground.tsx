/**
 * The debugging playground of the Robot Designer (#305): play a timestamped trajectory on the
 * definition, scrub it, and see joint travel against limits and the conditioning of the
 * Jacobian against time. A finding, a bookmark, a click on a plot and the timeline all move
 * the same cursor, and the 3D view, the TCP trail and the numbers follow it.
 *
 * Playback only poses the drawing; nothing is sent to a robot. Checks run on a bounded spread
 * of samples, are cancelled when the trajectory or a setting changes, and say what they did not
 * look at. There is no collision backend in the page, and it says so.
 */
import { Bookmark, BookmarkPlus, FileUp, Pause, Play, SkipBack, SkipForward, Trash2, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { show, unitOf, type Units } from "./DesignerInspector";
import { conditioning, defaultTarget, jacobian, NEAR_SINGULAR, poseOf, positionOf, TASK_ROWS, type TaskRow } from "./kinematics";
import type { RobotDefinition, Vector3 } from "./robotDefinition";
import { analyse, Cancelled, readTrajectory, sampleBefore, valuesAt, type Analysis, type Finding, type Trajectory, type TrajectoryProblem } from "./trajectory";

export interface Trail {
  /** The followed frame at the analysed samples; null where it cannot be placed. */
  points: (Vector3 | null)[];
  /** The followed frame at the cursor. */
  at: Vector3 | null;
  /** A recorded TCP, if the file has one, at the same samples. */
  recorded: Vector3[] | null;
}

interface Props {
  definition: RobotDefinition;
  units: Units;
  labelOf: (id: string) => string;
  onSelect: (id: string) => void;
  /** Joint values at the cursor, or null when nothing is loaded. */
  onPose: (values: Record<string, number> | null, note: string | null) => void;
  onTrail: (trail: Trail | null) => void;
  onClose: () => void;
  /** The motion that comes with a sample definition, if this is one. */
  sampleMotion?: { name: string; text: string } | null;
}

interface Mark {
  t: number;
  label: string;
}

const SPEEDS = [0.25, 0.5, 1, 2, 4];
const PRESETS: { label: string; rows: TaskRow[] }[] = [
  { label: "Planar position (vx, vy)", rows: ["vx", "vy"] },
  { label: "Position (vx, vy, vz)", rows: ["vx", "vy", "vz"] },
  { label: "Position and turn about z (vx, vy, wz)", rows: ["vx", "vy", "wz"] },
  { label: "All six (vx … wz)", rows: [...TASK_ROWS] },
];

const reducedMotion = () => typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const seconds = (t: number) => `${t.toFixed(3)} s`;

/** A strip of one series against time, with the cursor and optional limit lines. */
function Strip(props: {
  label: string;
  t: number[];
  values: (number | null)[];
  min: number;
  max: number;
  lines?: { at: number; label: string }[];
  bad?: (v: number) => boolean;
  cursor: number;
  span: [number, number];
  marks: number[];
  onSeek: (t: number) => void;
}) {
  const W = 600;
  const H = 46;
  const { t, values, min, max, span, bad: isBad } = props;
  const x = (time: number) => ((time - span[0]) / Math.max(1e-12, span[1] - span[0])) * W;
  const y = (v: number) => H - 4 - ((v - min) / Math.max(1e-12, max - min)) * (H - 8);
  const [from, to] = span;
  // The line and its marked points change with the data only, not with the cursor: drawn once,
  // and from at most about two points per pixel column of a long trajectory.
  const { d, bad } = useMemo(() => {
    const px = (time: number) => ((time - from) / Math.max(1e-12, to - from)) * W;
    const py = (v: number) => H - 4 - ((Math.min(max, Math.max(min, v)) - min) / Math.max(1e-12, max - min)) * (H - 8);
    const stride = Math.max(1, Math.floor(values.length / (2 * W)));
    let path = "";
    let gap = true;
    values.forEach((v, i) => {
      if (v === null || !Number.isFinite(v)) {
        gap = true;
        return;
      }
      if (i % stride && i !== values.length - 1) return;
      path += `${gap ? "M" : "L"}${px(t[i]).toFixed(1)} ${py(v).toFixed(1)}`;
      gap = false;
    });
    const out: { cx: number; cy: number }[] = [];
    let last = -1;
    values.forEach((v, i) => {
      if (v === null || !isBad?.(v)) return;
      const cx = Math.round(px(t[i]) * 2) / 2;
      if (cx !== last) out.push({ cx, cy: py(v) });
      last = cx;
    });
    return { d: path, bad: out };
  }, [t, values, min, max, from, to, isBad]);
  const seek = (e: React.MouseEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    props.onSeek(span[0] + ((e.clientX - box.left) / box.width) * (span[1] - span[0]));
  };
  return (
    <div className="playground-strip">
      <span className="playground-strip-label">{props.label}</span>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={`${props.label} against time`} onClick={seek}>
        {(props.lines ?? []).map((l) => (
          <line key={l.label} className="limit" x1={0} x2={W} y1={y(l.at)} y2={y(l.at)}>
            <title>{l.label}</title>
          </line>
        ))}
        <path d={d} className="series" />
        {bad.map((b) => (
          <circle key={b.cx} className="bad" cx={b.cx} cy={b.cy} r={2.2} />
        ))}
        {props.marks.map((m) => (
          <line key={m} className="mark" x1={x(m)} x2={x(m)} y1={0} y2={H} />
        ))}
        <line className="cursor" x1={x(props.cursor)} x2={x(props.cursor)} y1={0} y2={H} />
      </svg>
    </div>
  );
}

export function DesignerPlayground({ definition: d, units, labelOf, onSelect, onPose, onTrail, onClose, sampleMotion }: Props) {
  const [source, setSource] = useState<{ name: string; text: string } | null>(null);
  const [time, setTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [marks, setMarks] = useState<Mark[]>([]);
  const [target, setTarget] = useState<string>(() => defaultTarget(d) ?? "");
  const [rows, setRows] = useState<TaskRow[]>(["vx", "vy"]);
  const [length, setLength] = useState(0.5);
  const [threshold, setThreshold] = useState(NEAR_SINGULAR);
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  // The file is read again whenever the definition changes, so a fixed axis shows at once.
  const read = useMemo(() => (source ? readTrajectory(source.text, d) : null), [source, d]);
  const tr: Trajectory | null = read?.ok ? read.trajectory : null;
  const problems: TrajectoryProblem[] = read ? (read.ok ? read.warnings : read.errors) : [];
  const start = tr ? tr.t[0] : 0;
  const end = tr ? tr.t[tr.t.length - 1] : 1;
  const span: [number, number] = [start, end];
  const sample = tr ? sampleBefore(tr, time) : 0;
  const exact = !!tr && Math.abs(tr.t[sample] - time) < 1e-12;
  const values = useMemo(() => (tr ? valuesAt(tr, time) : null), [tr, time]);
  const places = useMemo(() => [...(d.frames ?? []).filter((f) => f.transform).map((f) => f.id), ...(d.links ?? []).map((l) => l.id)], [d]);
  const followed = places.includes(target) ? target : (defaultTarget(d) ?? "");

  // Checks: one run at a time; a newer trajectory or setting aborts the older run, and an
  // aborted run never writes its result.
  useEffect(() => {
    setAnalysis(null);
    if (!tr || !followed) return;
    const controller = new AbortController();
    setProgress({ done: 0, total: 1 });
    analyse(d, tr, { target: followed, rows, characteristicLength: length, threshold }, controller.signal, (done, total) => {
      if (!controller.signal.aborted) setProgress({ done, total });
    })
      .then((a) => {
        if (controller.signal.aborted) return;
        setAnalysis(a);
        setProgress(null);
      })
      .catch((e) => {
        if (!(e instanceof Cancelled)) throw e;
      });
    return () => controller.abort();
  }, [d, tr, followed, rows, length, threshold]);

  // The numbers at the cursor: cheap, so computed at once for the exact pose shown.
  const at = useMemo(() => {
    if (!values || !followed) return null;
    const pose = poseOf(d, followed, values);
    const j = pose ? jacobian(d, followed, values) : null;
    return { tcp: pose ? positionOf(pose) : null, cond: j && j.joints.length ? conditioning(j, rows, length, threshold) : null };
  }, [d, values, followed, rows, length, threshold]);

  // Per joint: its values, the plot's range and its limits; computed once per trajectory.
  const series = useMemo(
    () =>
      (tr?.joints ?? []).map((id, c) => {
        const limit = (d.joints ?? []).find((j) => j.id === id)?.limit;
        const lower = limit?.lower;
        const upper = limit?.upper;
        const v = tr!.q.map((row) => row[c]);
        let lo = lower ?? Infinity;
        let hi = upper ?? -Infinity;
        for (const x of v) {
          if (x < lo) lo = x;
          if (x > hi) hi = x;
        }
        const pad = (hi - lo) * 0.08 || 0.1;
        return {
          id,
          values: v,
          min: lo - pad,
          max: hi + pad,
          lines: [...(lower != null ? [{ at: lower, label: `lower limit ${lower}` }] : []), ...(upper != null ? [{ at: upper, label: `upper limit ${upper}` }] : [])],
          bad: (x: number) => (lower != null && x < lower) || (upper != null && x > upper),
        };
      }),
    [tr, d],
  );
  const conditionTimes = useMemo(() => (analysis && tr ? analysis.samples.map((i) => tr.t[i]) : []), [analysis, tr]);
  const belowThreshold = useMemo(() => (v: number) => v < threshold, [threshold]);

  const recordedAt = tr?.recorded && exact ? tr.recorded.positions[sample] : null;
  useEffect(() => {
    if (!tr || !values) {
      onPose(null, null);
      return;
    }
    onPose(values, `Playback at t = ${seconds(time)}${exact ? `, sample ${sample}` : `, between samples ${sample} and ${sample + 1}`}. Only this drawing moves; nothing is sent to a robot.`);
  }, [tr, values, time, sample, exact, onPose]);
  useEffect(() => {
    onTrail(analysis && tr ? { points: analysis.tcp, at: at?.tcp ?? null, recorded: tr.recorded ? analysis.samples.map((i) => tr.recorded!.positions[i]) : null } : null);
  }, [analysis, tr, at, onTrail]);
  useEffect(
    () => () => {
      onPose(null, null);
      onTrail(null);
    },
    [onPose, onTrail],
  );

  // Playback: wall-clock time times speed. With reduced motion it jumps from sample to sample.
  useEffect(() => {
    if (!playing || !tr) return;
    const reduced = reducedMotion();
    let last = performance.now();
    let frame = 0;
    const tick = (now: number) => {
      const dt = ((now - last) / 1000) * speed;
      setTime((t) => {
        let next = t + dt;
        if (reduced) next = tr.t[Math.min(tr.t.length - 1, sampleBefore(tr, next))];
        if (next >= end) {
          setPlaying(false);
          return end;
        }
        return next;
      });
      last = now;
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, tr, speed, end]);

  const seek = (t: number) => setTime(Math.min(span[1], Math.max(span[0], t)));
  const toSample = (i: number) => tr && setTime(tr.t[Math.max(0, Math.min(tr.t.length - 1, i))]);
  const step = (by: number) => {
    if (!tr) return;
    setPlaying(false);
    toSample(by < 0 && !exact ? sample : sample + by);
  };
  const follow = (f: Finding) => {
    setPlaying(false);
    toSample(f.sample);
    if (f.joint) onSelect(f.joint);
  };
  const load = (name: string, text: string) => {
    setSource({ name, text });
    setPlaying(false);
    setMarks([]);
    const r = readTrajectory(text, d);
    setTime(r.ok ? r.trajectory.t[0] : 0);
  };
  const onFile = async (file: File | undefined) => {
    if (file) load(file.name, await file.text());
  };
  const onKey = (e: KeyboardEvent) => {
    if ((e.target as HTMLElement).tagName === "INPUT" || (e.target as HTMLElement).tagName === "SELECT") return;
    if (e.key === ",") step(-1);
    else if (e.key === ".") step(1);
    else return;
    e.preventDefault();
  };

  // Shown to 0.1 mm and 0.001 degree (or the same in m and rad); exact values are in the file.
  const fixed = (v: number, q: "length" | "angle") => {
    const unit = unitOf(q, units);
    const digits = unit === "mm" ? 1 : unit === "m" ? 4 : unit === "deg" ? 3 : 5;
    return `${Number(show(v, q, units)).toFixed(digits)} ${unit}`;
  };
  const angle = (v: number, prismatic: boolean) => fixed(v, prismatic ? "length" : "angle");
  const round = (v: number, digits = 4) => Number(v.toPrecision(digits));
  const len = (v: number) => fixed(v, "length");

  return (
    <section className="designer-playground" aria-label="Playground" onKeyDown={onKey}>
      <div className="playground-head">
        <h3>
          Playground <span className="designer-meta">play a trajectory on the definition: nothing is sent to a robot</span>
        </h3>
        <div className="button-row">
          {sampleMotion && (
            <button type="button" className="button small" onClick={() => load(sampleMotion.name, sampleMotion.text)}>
              <Play aria-hidden /> Sample motion
            </button>
          )}
          <button type="button" className="button small" onClick={() => fileInput.current?.click()}>
            <FileUp aria-hidden /> Open trajectory
          </button>
          <input ref={fileInput} type="file" accept=".json,application/json" hidden onChange={(e) => void onFile(e.target.files?.[0]).then(() => (e.target.value = ""))} />
          <button type="button" className="button small" onClick={onClose} aria-label="Close the playground">
            <X aria-hidden /> Close
          </button>
        </div>
      </div>
      {!source && (
        <p className="designer-meta">
          Open a <code>rdsa.trajectory</code> file: joint ids, time stamps, units, interpolation and the root frame, all stated in the file (docs/designer.md). Keys: <kbd>,</kbd> and{" "}
          <kbd>.</kbd> step one sample.
        </p>
      )}
      {source && read && !read.ok && (
        <div className="playground-problems" role="alert">
          <strong>{source.name} is not loaded:</strong>
          <ul>
            {problems.map((p, i) => (
              <li key={i}>
                <code>{p.code}</code> {p.message}
              </li>
            ))}
          </ul>
        </div>
      )}
      {tr && (
        <>
          <div className="playground-transport" role="toolbar" aria-label="Playback">
            <button type="button" className="button small" onClick={() => step(-1)} aria-label="Previous sample" title="Previous sample (,)">
              <SkipBack aria-hidden />
            </button>
            <button type="button" className="button small primary" onClick={() => (time >= span[1] && seek(span[0]), setPlaying((p) => !p))} aria-label={playing ? "Pause" : "Play"}>
              {playing ? <Pause aria-hidden /> : <Play aria-hidden />} {playing ? "Pause" : "Play"}
            </button>
            <button type="button" className="button small" onClick={() => step(1)} aria-label="Next sample" title="Next sample (.)">
              <SkipForward aria-hidden />
            </button>
            <input
              type="range"
              className="playground-scrub"
              aria-label="Time"
              min={span[0]}
              max={span[1]}
              step="any"
              value={time}
              onChange={(e) => (setPlaying(false), seek(Number(e.target.value)))}
            />
            <span className="mono playground-time" aria-live="off">
              {seconds(time)} · {exact ? `sample ${sample}` : `after sample ${sample}`} of {tr.t.length}
            </span>
            <label className="designer-profile">
              Speed
              <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))}>
                {SPEEDS.map((s) => (
                  <option key={s} value={s}>
                    {s}×
                  </option>
                ))}
              </select>
            </label>
            <button type="button" className="button small" onClick={() => setMarks((m) => [...m, { t: time, label: `${seconds(time)}${exact ? `, sample ${sample}` : ""}` }].sort((a, b) => a.t - b.t))}>
              <BookmarkPlus aria-hidden /> Bookmark
            </button>
          </div>
          <div className="playground-body">
            <div className="playground-plots">
              {series.map(({ id, values: v, min, max, lines, bad }) => (
                <Strip
                  key={id}
                  label={labelOf(id)}
                  t={tr.t}
                  values={v}
                  min={min}
                  max={max}
                  lines={lines}
                  bad={bad}
                  cursor={time}
                  span={span}
                  marks={marks.map((m) => m.t)}
                  onSeek={(t) => (setPlaying(false), seek(t))}
                />
              ))}
              {analysis && (
                <Strip
                  label="σmin / σmax"
                  t={conditionTimes}
                  values={analysis.inverseCondition}
                  min={0}
                  max={1}
                  lines={[{ at: threshold, label: `near singular below ${threshold}` }]}
                  bad={belowThreshold}
                  cursor={time}
                  span={span}
                  marks={marks.map((m) => m.t)}
                  onSeek={(t) => (setPlaying(false), seek(t))}
                />
              )}
              {progress && (
                <p className="designer-meta" role="status">
                  Checking {progress.done} of {progress.total} samples…
                </p>
              )}
            </div>
            <div className="playground-side">
              <table className="playground-values">
                <caption>At the cursor</caption>
                <tbody>
                  {tr.joints.map((id) => {
                    const joint = (d.joints ?? []).find((j) => j.id === id)!;
                    return (
                      <tr key={id}>
                        <th scope="row">
                          <button type="button" className="link-button" onClick={() => onSelect(id)}>
                            {labelOf(id)}
                          </button>
                        </th>
                        <td className="mono">{angle(values![id], joint.type === "prismatic")}</td>
                      </tr>
                    );
                  })}
                  <tr>
                    <th scope="row">{labelOf(followed)}</th>
                    <td className="mono">{at?.tcp ? at.tcp.map(len).join(", ") : "cannot be placed"}</td>
                  </tr>
                  {tr.recorded && (
                    <tr>
                      <th scope="row">Recorded</th>
                      <td className="mono">
                        {recordedAt && at?.tcp
                          ? `${recordedAt.map(len).join(", ")} (off by ${len(Math.hypot(...recordedAt.map((v, k) => v - at.tcp![k])))})`
                          : "only at samples"}
                      </td>
                    </tr>
                  )}
                  {at?.cond && (
                    <>
                      <tr>
                        <th scope="row">σmin, σmax</th>
                        <td className="mono">
                          {round(at.cond.sigmaMin)}, {round(at.cond.sigmaMax)} m
                        </td>
                      </tr>
                      <tr>
                        <th scope="row">σmin / σmax</th>
                        <td className={`mono${at.cond.nearSingular ? " warn" : ""}`}>
                          {round(at.cond.inverseCondition, 3)}
                          {at.cond.nearSingular ? " near singular" : ""} · rank {at.cond.rank} of {Math.min(rows.length, tr.joints.length)}
                        </td>
                      </tr>
                    </>
                  )}
                </tbody>
              </table>
              {marks.length > 0 && (
                <ul className="playground-marks" aria-label="Bookmarks">
                  {marks.map((m, i) => (
                    <li key={`${m.t}-${i}`}>
                      <button type="button" className="link-button" onClick={() => (setPlaying(false), seek(m.t))}>
                        <Bookmark aria-hidden /> {m.label}
                      </button>
                      <button type="button" className="icon-button" aria-label={`Remove bookmark ${m.label}`} onClick={() => setMarks((all) => all.filter((_, k) => k !== i))}>
                        <Trash2 aria-hidden />
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
          <div className="playground-findings">
            <h4>Findings {analysis && <span className="designer-meta">in {analysis.samples.length} checked samples</span>}</h4>
            {analysis && !analysis.findings.length && <p className="designer-meta">None in the checked samples.</p>}
            <ul>
              {(analysis?.findings ?? []).map((f, i) => (
                <li key={i} className={f.level}>
                  <button type="button" className="link-button" onClick={() => follow(f)}>
                    Sample {f.sample}
                  </button>{" "}
                  <code>{f.code}</code> {f.message}
                </li>
              ))}
            </ul>
            {problems.length > 0 && (
              <ul className="playground-warnings">
                {problems.map((p, i) => (
                  <li key={i}>
                    <code>{p.code}</code> {p.message}
                  </li>
                ))}
              </ul>
            )}
            <details>
              <summary>What is and is not checked</summary>
              <ul>
                <li>
                  Jacobian of <strong>{labelOf(followed)}</strong>, in the root link's frame at its origin; rows {rows.join(", ")}; angular rows times L = {length} m. Near singular: σmin / σmax below{" "}
                  {threshold}.
                </li>
                {(analysis?.notChecked ?? []).map((n) => (
                  <li key={n}>{n}</li>
                ))}
                <li>
                  <span className="status status-not_run">NOT_RUN</span> Collision: this page has no collision backend, so no contact pair is computed at any sample. The local service
                  with collision geometry (#268) is needed for that.
                </li>
                <li>
                  <span className="status status-not_run">NOT_RUN</span> Reach: not offered here, because it needs an inverse kinematics solver for this robot.
                </li>
              </ul>
            </details>
          </div>
          <details className="playground-settings">
            <summary>Analysis settings</summary>
            <div className="playground-settings-grid">
              <label>
                Follow
                <select value={followed} onChange={(e) => setTarget(e.target.value)}>
                  {places.map((p) => (
                    <option key={p} value={p}>
                      {labelOf(p)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Task rows
                <select value={PRESETS.findIndex((p) => p.rows.join() === rows.join())} onChange={(e) => setRows(PRESETS[Number(e.target.value)].rows)}>
                  {PRESETS.map((p, i) => (
                    <option key={p.label} value={i}>
                      {p.label}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Characteristic length L (m)
                <input type="number" min={0.001} step={0.01} value={length} onChange={(e) => Number(e.target.value) > 0 && setLength(Number(e.target.value))} />
              </label>
              <label>
                Near singular below
                <input type="number" min={0} max={1} step={0.01} value={threshold} onChange={(e) => setThreshold(Math.min(1, Math.max(0, Number(e.target.value))))} />
              </label>
            </div>
            <p className="designer-meta">L and the threshold are settings of this check, not properties of the robot. Rows are in the root link's frame.</p>
          </details>
        </>
      )}
      <p className="sr-only" aria-live="polite">
        {tr && !playing ? `t ${seconds(time)}, sample ${sample}` : ""}
      </p>
    </section>
  );
}
