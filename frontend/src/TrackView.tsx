import {
  CircleAlert,
  CircleCheck,
  CircleHelp,
  CircleMinus,
  Download,
  FlaskConical,
  ShieldCheck,
  ShieldOff,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import type { URDFRobot } from "urdf-loader";
import { DropZone } from "./DropZone";
import { HOSTED, REPOSITORY } from "./site";
import {
  CONCLUSION,
  estimateText,
  HYPOTHESIS,
  listed,
  mm,
  mrad,
  amount,
  parseTrack,
  redacted,
  STATUS,
  trackOnService,
  WARNING_GROUPS,
  type Filter,
  type Order,
  type Sample,
  type Status,
  type Track,
} from "./trackModel";
import { buildScene, COLORS, loadArm } from "./trackScene";
import { useStage } from "./useStage";

const ICONS: Record<Status, typeof CircleCheck> = {
  pass: CircleCheck,
  fail: CircleAlert,
  unknown: CircleHelp,
  not_run: CircleMinus,
};

function StatusOf({ status }: { status: Status }) {
  const Icon = ICONS[status];
  return (
    <span className={`doctor-status ${status}`}>
      <Icon aria-hidden /> {STATUS[status]}
    </span>
  );
}

const hex = (color: number) => `#${color.toString(16).padStart(6, "0")}`;

/** The arm, both paths and the residual vectors, with the chosen sample posed. */
function TrackViewport({
  track,
  robot,
  selected,
  scale,
}: {
  track: Track;
  robot: URDFRobot | null;
  selected: Sample | null;
  scale: number;
}) {
  const mount = useRef<HTMLDivElement>(null);
  const stage = useStage(mount);
  const scene = useRef<ReturnType<typeof buildScene> | null>(null);
  const latest = useRef({ selected, scale });
  latest.current = { selected, scale };

  useEffect(() => {
    const s = stage.current;
    if (!s) return;
    const built = buildScene(track, robot);
    scene.current = built;
    s.scene.add(built.root);
    built.update(latest.current.selected, latest.current.scale);
    s.fit(built.box());
    return () => {
      built.dispose();
      scene.current = null;
      s.redraw();
    };
  }, [stage, track, robot]);

  useEffect(() => {
    scene.current?.update(selected, scale);
    stage.current?.redraw();
  }, [stage, selected, scale]);

  return (
    <div className="track-viewport">
      <div ref={mount} className="track-stage" data-testid="track-stage" />
      <ul className="track-legend" aria-label="Legend">
        <li>
          <i style={{ background: hex(COLORS.predicted) }} /> Predicted by the model
        </li>
        <li>
          <i style={{ background: hex(COLORS.observed) }} /> Observed
        </li>
        <li>
          <i style={{ background: hex(COLORS.outlier) }} /> Outlier
        </li>
        <li>
          <i className="dashed" /> Holdout
        </li>
      </ul>
    </div>
  );
}

type Trace = "residual" | "x" | "y" | "z";

/** Residuals, or predicted and observed coordinates, over the samples: click to choose one. */
function TracePlot({
  track,
  selected,
  onSelect,
}: {
  track: Track;
  selected: Sample | null;
  onSelect: (s: Sample) => void;
}) {
  const [trace, setTrace] = useState<Trace>("residual");
  const samples = track.samples;
  const W = 640;
  const H = 150;
  const pad = 30;
  const series = useMemo(() => {
    if (trace === "residual")
      return [{ name: "residual", color: hex(COLORS.observed), values: samples.map((s) => s.position_m * 1000) }];
    const k = { x: 0, y: 1, z: 2 }[trace];
    return [
      { name: "predicted", color: hex(COLORS.predicted), values: samples.map((s) => s.predicted.xyz[k]) },
      { name: "observed", color: hex(COLORS.observed), values: samples.map((s) => s.observed.xyz[k]) },
    ];
  }, [samples, trace]);
  const all = series.flatMap((s) => s.values);
  const tolerance = trace === "residual" ? track.tolerance.position_m * 1000 : null;
  const lo = trace === "residual" ? 0 : Math.min(...all);
  const hi = Math.max(...all, tolerance ?? -Infinity, lo + 1e-6);
  const x = (i: number) => pad + (i / Math.max(samples.length - 1, 1)) * (W - pad - 8);
  const y = (v: number) => H - pad + 10 - ((v - lo) / (hi - lo)) * (H - pad - 4);
  const pick = (clientX: number, rect: DOMRect) => {
    const f = ((clientX - rect.left) / rect.width) * W;
    const i = Math.round(((f - pad) / (W - pad - 8)) * (samples.length - 1));
    const s = samples[Math.max(0, Math.min(samples.length - 1, i))];
    if (s) onSelect(s);
  };
  const split = samples.findIndex((s) => s.set === "holdout");
  const unit = trace === "residual" ? "mm" : "m";
  return (
    <figure className="track-trace">
      <div className="segmented small" role="group" aria-label="Trace">
        {(["residual", "x", "y", "z"] as Trace[]).map((t) => (
          <button key={t} type="button" aria-pressed={trace === t} onClick={() => setTrace(t)}>
            {t === "residual" ? "Residual" : t}
          </button>
        ))}
      </div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={trace === "residual" ? "Position residual of each sample" : `Predicted and observed ${trace} of each sample`}
        onClick={(e) => pick(e.clientX, e.currentTarget.getBoundingClientRect())}
      >
        <text x={4} y={12} className="track-axis">
          {hi.toFixed(trace === "residual" ? 1 : 3)} {unit}
        </text>
        <text x={4} y={H - pad + 10} className="track-axis">
          {lo.toFixed(trace === "residual" ? 1 : 3)}
        </text>
        {split > 0 && (
          <>
            <line x1={x(split) - 2} x2={x(split) - 2} y1={4} y2={H - pad + 10} className="track-split" />
            <text x={x(split) + 2} y={H - 4} className="track-axis">
              holdout
            </text>
          </>
        )}
        <text x={pad} y={H - 4} className="track-axis">
          fit
        </text>
        {tolerance !== null && (
          <line x1={pad} x2={W - 8} y1={y(tolerance)} y2={y(tolerance)} className="track-tolerance" />
        )}
        {series.map((s) => (
          <polyline
            key={s.name}
            fill="none"
            stroke={s.color}
            strokeWidth={1.5}
            points={s.values.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ")}
          />
        ))}
        {trace === "residual" &&
          samples
            .filter((s) => s.outlier)
            .map((s) => (
              <circle key={s.index} cx={x(s.index)} cy={y(s.position_m * 1000)} r={3.5} fill={hex(COLORS.outlier)} />
            ))}
        {selected && (
          <line x1={x(selected.index)} x2={x(selected.index)} y1={4} y2={H - pad + 10} className="track-cursor" />
        )}
      </svg>
      <figcaption className="doctor-muted">
        {tolerance !== null ? `Dashed: the tolerance, ${tolerance.toFixed(2)} mm. ` : ""}Click to
        choose a sample.
      </figcaption>
    </figure>
  );
}

function SampleTable({
  track,
  selected,
  onSelect,
}: {
  track: Track;
  selected: Sample | null;
  onSelect: (s: Sample) => void;
}) {
  const [order, setOrder] = useState<Order>("worst");
  const [filter, setFilter] = useState<Filter>("all");
  const rows = listed(track.samples, order, filter).slice(0, 200);
  const move = (event: KeyboardEvent, s: Sample) => {
    const i = rows.indexOf(s);
    const next = event.key === "ArrowDown" ? rows[i + 1] : event.key === "ArrowUp" ? rows[i - 1] : null;
    if (next) {
      event.preventDefault();
      onSelect(next);
      document.getElementById(`track-sample-${next.index}`)?.focus();
    }
  };
  return (
    <div className="track-samples">
      <div className="doctor-filter">
        <label>
          Order{" "}
          <select value={order} onChange={(e) => setOrder(e.target.value as Order)}>
            <option value="worst">Worst first</option>
            <option value="time">In time</option>
          </select>
        </label>
        <label>
          Show{" "}
          <select value={filter} onChange={(e) => setFilter(e.target.value as Filter)}>
            <option value="all">All samples</option>
            <option value="fit">Fit</option>
            <option value="holdout">Holdout</option>
            <option value="outliers">Outliers</option>
          </select>
        </label>
      </div>
      <table aria-label="Samples">
        <thead>
          <tr>
            <th>Sample</th>
            <th>Row</th>
            <th>Set</th>
            <th>Position</th>
            <th>Angle</th>
            <th>Paired</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((s) => (
            <tr key={s.index} aria-selected={selected?.index === s.index} className={s.outlier ? "outlier" : undefined}>
              <td>
                <button
                  id={`track-sample-${s.index}`}
                  type="button"
                  className="link-button"
                  onClick={() => onSelect(s)}
                  onKeyDown={(e) => move(e, s)}
                >
                  #{s.index}
                </button>
                {s.outlier && <span className="track-flag">outlier</span>}
              </td>
              <td>{s.row}</td>
              <td>{s.set}</td>
              <td>{mm(s.position_m)}</td>
              <td>{mrad(s.angle_rad)}</td>
              <td>
                {s.method}
                {s.method !== "exact" ? `, ${(s.skew_s * 1000).toFixed(1)} ms` : ""}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Selected({ track, sample }: { track: Track; sample: Sample }) {
  const f = (v: number[]) => v.map((x) => (x * 1000).toFixed(2)).join(", ");
  return (
    <dl className="track-selected" aria-label="Chosen sample">
      <dt>Sample</dt>
      <dd>
        #{sample.index}, row {sample.row} of the {sample.set} recording, t = {sample.t.toFixed(3)} s
      </dd>
      <dt>Residual</dt>
      <dd>
        {mm(sample.position_m)}, {mrad(sample.angle_rad)}
      </dd>
      <dt>In {track.base}</dt>
      <dd>({f(sample.residual)}) mm</dd>
      <dt>In {track.model_frame}</dt>
      <dd>({f(sample.residual_tool)}) mm</dd>
      <dt>Joints</dt>
      <dd>
        {track.joints.map((j, i) => `${j} ${sample.q[i].toFixed(3)}`).join(", ")}
      </dd>
    </dl>
  );
}

function StatCard({ title, stat, unit }: { title: string; stat: Track["position"]; unit: (v: number) => string }) {
  if (!stat) return null;
  return (
    <div className="track-stat">
      <h4>{title}</h4>
      <p>
        <strong>{unit(stat.median)}</strong> median
      </p>
      <p className="doctor-muted">
        95% interval {unit(stat.median_ci95[0])} to {unit(stat.median_ci95[1])}
      </p>
      <p>
        p95 {unit(stat.p95)} · max {unit(stat.max)} · {stat.n} samples
      </p>
    </div>
  );
}

/** The result of one recorded path. */
export function TrackReport({ track, robot }: { track: Track; robot: URDFRobot | null }) {
  const [selected, setSelected] = useState<Sample | null>(
    () => (track.position ? track.samples[track.position.worst] ?? null : null),
  );
  const [scale, setScale] = useState(10);
  const files = useMemo(() => {
    const blob = (value: unknown) =>
      URL.createObjectURL(new Blob([JSON.stringify(value, null, 1)], { type: "application/json" }));
    return { full: blob(track), shared: blob(redacted(track)) };
  }, [track]);
  useEffect(
    () => () => {
      URL.revokeObjectURL(files.full);
      URL.revokeObjectURL(files.shared);
    },
    [files],
  );
  const worst = track.position ? track.samples[track.position.worst] : null;
  const position = track.hypotheses.filter((h) => h.kind === "position");
  const orientation = track.hypotheses.filter((h) => h.kind === "orientation");

  return (
    <section className="track-report" aria-label="Recorded path report">
      <div className="doctor-summary">
        <StatusOf status={track.report.status} />
        <div>
          <h3>
            {track.model_frame} in {track.base}
          </h3>
          <p className="doctor-muted">
            Model <code>{track.binding.model_sha256.slice(0, 19)}…</code> · recording{" "}
            <code>{track.binding.recording_sha256.slice(0, 19)}…</code> · calibration{" "}
            {track.binding.calibration_revision ?? "none"}
          </p>
        </div>
        <span className={`track-badge ${track.independent ? "yes" : "no"}`}>
          {track.independent ? <ShieldCheck aria-hidden /> : <ShieldOff aria-hidden />}
          {track.independent ? "Independently verified" : "Not independently verified"}
        </span>
      </div>

      <ul className="track-checks" aria-label="Checks">
        {track.checks.map((c) => (
          <li key={c.id}>
            <StatusOf status={c.status} /> <strong>{c.id.replace(/_/g, " ")}</strong>: {c.summary}
          </li>
        ))}
      </ul>

      <div className="track-conclusions">
        {(["position", "orientation"] as const).map((kind) =>
          track.conclusion[kind] ? (
            <p key={kind} className={`track-conclusion ${track.conclusion[kind]}`}>
              <strong>
                {kind === "position" ? "Position" : "Orientation"}: {CONCLUSION[track.conclusion[kind]!]}.
              </strong>{" "}
              {track.explanation[kind]}
            </p>
          ) : null,
        )}
      </div>

      {track.samples.length > 0 ? (
        <>
          <div className="track-stats">
            <StatCard title="Position residual" stat={track.position} unit={(v) => mm(v)} />
            <StatCard title="Angle residual" stat={track.angle} unit={(v) => mrad(v)} />
            {worst && (
              <div className="track-stat">
                <h4>Worst sample</h4>
                <p>
                  <button type="button" className="link-button" onClick={() => setSelected(worst)}>
                    #{worst.index}, row {worst.row}
                  </button>
                </p>
                <p className="doctor-muted">
                  {mm(worst.position_m)} in the {worst.set} set{worst.outlier ? ", an outlier" : ""}
                </p>
              </div>
            )}
          </div>
          <div className="track-view">
            <TrackViewport track={track} robot={robot} selected={selected} scale={scale} />
            <div className="track-side">
              <label className="track-scale">
                Residuals drawn{" "}
                <select value={scale} onChange={(e) => setScale(Number(e.target.value))}>
                  {[1, 10, 50, 100].map((k) => (
                    <option key={k} value={k}>
                      ×{k}
                    </option>
                  ))}
                </select>
              </label>
              {selected ? <Selected track={track} sample={selected} /> : <p>Choose a sample.</p>}
              {!robot && <p className="doctor-muted">Open the model's URDF to see the arm.</p>}
            </div>
          </div>
          <TracePlot track={track} selected={selected} onSelect={setSelected} />
          <SampleTable track={track} selected={selected} onSelect={setSelected} />
        </>
      ) : (
        <p className="doctor-notice" role="note">
          {track.redacted
            ? "This result is redacted: it has statistics but no recorded value."
            : "No residuals were computed."}
        </p>
      )}

      {track.hypotheses.length > 0 && (
        <>
          <h3>Possible causes</h3>
          <p className="doctor-muted">
            Each is fitted on the fit samples and judged on the holdout. Separability of base and
            tool: {track.separability === null ? "–" : track.separability.toFixed(2)} (0: the
            tool did not turn enough to tell them apart).
          </p>
          <table className="track-hypotheses" aria-label="Possible causes">
            <thead>
              <tr>
                <th>Rank</th>
                <th>Cause</th>
                <th>Estimate</th>
                <th>Holdout before → after</th>
                <th>Why</th>
              </tr>
            </thead>
            <tbody>
              {[...position, ...orientation].map((h) => (
                <tr key={`${h.kind}-${h.id}`} className={h.supported ? "supported" : undefined}>
                  <td>{h.rank ?? "–"}</td>
                  <td>
                    {HYPOTHESIS[h.id] ?? h.id} <span className="doctor-muted">({h.kind})</span>
                    {h.supported && <span className="track-flag ok">supported</span>}
                  </td>
                  <td>{h.identifiable ? estimateText(h) : "not identifiable"}</td>
                  <td>
                    {amount(h, h.holdout_before)} → {amount(h, h.holdout_after)}
                  </td>
                  <td className="doctor-muted">{h.why}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      {track.drafts.map((d) => (
        <div key={d.hypothesis} className="track-draft" role="note">
          <h4>
            <FlaskConical aria-hidden /> Draft correction, not applied
          </h4>
          <p>
            {HYPOTHESIS[d.hypothesis] ?? d.hypothesis}: {d.change}.
          </p>
          <pre>{JSON.stringify(d.values, null, 1)}</pre>
          <p className="doctor-muted">
            On the holdout it would leave {d.holdout_after === null ? "–" : (d.holdout_after * 1000).toFixed(3)} of{" "}
            {d.holdout_before === null ? "–" : (d.holdout_before * 1000).toFixed(3)} (mm or mrad). It needs an
            engineer's review; nothing here changes the model, the mapping, a controller or a calibration.
          </p>
        </div>
      ))}

      <h3>Warnings, apart from model errors</h3>
      <div className="track-warnings">
        {WARNING_GROUPS.map(([key, label, what]) => (
          <div key={key} className="track-warning-group">
            <h4>
              {label} <span className="doctor-muted">({what})</span>
            </h4>
            {track.warnings[key].length === 0 ? (
              <p className="doctor-muted">None.</p>
            ) : (
              <ul>
                {track.warnings[key].map((d, i) => (
                  <li key={`${d.code}-${i}`}>
                    <code>{d.code}</code> {d.message}
                    {d.next_action ? <span className="doctor-muted"> {d.next_action}</span> : null}
                  </li>
                ))}
              </ul>
            )}
          </div>
        ))}
      </div>

      <p className="doctor-muted">
        Excluded: {track.exclusions.outliers.length} outliers from the causes,{" "}
        {Object.values(track.exclusions.unpaired).reduce((a, b) => a + b, 0)} observations not paired,{" "}
        {Object.values(track.exclusions.rejected_rows).reduce((a, b) => a + b, 0)} rows refused,{" "}
        {track.exclusions.without_orientation} samples without orientation. Tolerance{" "}
        {mm(track.tolerance.position_m)}, {mrad(track.tolerance.angle_rad)}.
      </p>
      <div className="track-downloads">
        <a className="button small" href={files.full} download="track.json">
          <Download aria-hidden /> Result JSON
        </a>
        <a className="button small" href={files.shared} download="track-redacted.json">
          <Download aria-hidden /> Redacted, to share
        </a>
      </div>
    </section>
  );
}

interface Inputs {
  urdf: File[];
  mapping: File[];
  joints: File[];
  observations: File[];
  holdoutJoints: File[];
  holdoutObservations: File[];
  calibration: File[];
}

const NONE: Inputs = {
  urdf: [],
  mapping: [],
  joints: [],
  observations: [],
  holdoutJoints: [],
  holdoutObservations: [],
  calibration: [],
};

const read = (files: File[]) => (files[0] ? files[0].text() : Promise.resolve(undefined));

/** A recorded TCP path against the model (#330). */
export function TrackView() {
  const [inputs, setInputs] = useState<Inputs>(NONE);
  const [result, setResult] = useState<{ track: Track; robot: URDFRobot | null } | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [positionMm, setPositionMm] = useState("1");
  const [angleMrad, setAngleMrad] = useState("5");
  const set = (key: keyof Inputs) => (files: File[]) => setInputs((now) => ({ ...now, [key]: files }));

  const show = (track: Track, urdf: string | undefined) => {
    let robot: URDFRobot | null = null;
    if (urdf) robot = loadArm(urdf);
    setResult({ track, robot });
  };

  const fail = (problem: unknown) => {
    setResult(null);
    setError(problem instanceof Error ? problem.message : String(problem));
  };

  const example = async () => {
    setError("");
    try {
      const [track, urdf] = await Promise.all([
        import("./trackExample/track.json?raw").then((m) => m.default as string),
        import("./trackExample/arm.urdf?raw").then((m) => m.default as string),
      ]);
      show(parseTrack(track), urdf);
    } catch (problem) {
      fail(problem);
    }
  };

  const openResult = async (files: File[]) => {
    setError("");
    const json = files.find((f) => /\.json$/i.test(f.name));
    const urdf = files.find((f) => /\.urdf$/i.test(f.name));
    if (!json) {
      fail(new Error("Choose the result .json, and the model's .urdf to see the arm."));
      return;
    }
    try {
      show(parseTrack(await json.text()), urdf ? await urdf.text() : undefined);
    } catch (problem) {
      fail(problem);
    }
  };

  const run = async () => {
    setBusy(true);
    setError("");
    try {
      const [urdf, mapping, joints, observations, hj, ho, calibration] = await Promise.all([
        read(inputs.urdf),
        read(inputs.mapping),
        read(inputs.joints),
        read(inputs.observations),
        read(inputs.holdoutJoints),
        read(inputs.holdoutObservations),
        read(inputs.calibration),
      ]);
      if (!urdf || !mapping || !joints || !observations)
        throw new Error("A model, a mapping, joint states and observations are needed.");
      let mappingData: unknown;
      let calibrationData: unknown;
      try {
        mappingData = JSON.parse(mapping);
        calibrationData = calibration ? JSON.parse(calibration) : undefined;
      } catch {
        throw new Error("The mapping or the calibration is not JSON.");
      }
      const track = await trackOnService({
        urdf,
        mapping: mappingData,
        joints_csv: joints,
        observations_csv: observations,
        holdout_joints_csv: hj,
        holdout_observations_csv: ho,
        calibration: calibrationData,
        tolerance: { position_m: Number(positionMm) / 1000, angle_rad: Number(angleMrad) / 1000 },
      });
      show(track, urdf);
    } catch (problem) {
      fail(problem);
    } finally {
      setBusy(false);
    }
  };

  const ready = inputs.urdf.length && inputs.mapping.length && inputs.joints.length && inputs.observations.length;
  return (
    <main className="doctor track">
      <div className="doctor-intro">
        <h2>Recorded path</h2>
        <p>
          Compare where a measured tool was with where the model says it was, at the recorded
          joint positions: how far off, in which direction, and whether a base shift, a tool
          offset or a clock offset explains it. Advisory and offline: nothing here changes the
          model or commands a robot.
        </p>
      </div>
      {HOSTED ? (
        <p className="doctor-notice" role="note">
          Comparing recordings needs the RDSA server on your computer (<code>./run.sh</code>),
          or run <code>python3 -m rdsa.applications.tracking</code> and open its result here.
          The files stay in this browser.{" "}
          <a href={`${REPOSITORY}/blob/master/docs/tcp-track.md`}>How it works</a>
        </p>
      ) : (
        <div className="track-inputs">
          <DropZone label="Model" title="Drop the model .urdf" hint="The model to check" accept=".urdf" files={inputs.urdf} onFiles={set("urdf")} />
          <DropZone label="Mapping" title="Drop the mapping .json" hint="rdsa.recording-mapping" accept=".json" files={inputs.mapping} onFiles={set("mapping")} />
          <DropZone label="Joint states" title="Drop the joint .csv" hint="One column per joint" accept=".csv" files={inputs.joints} onFiles={set("joints")} />
          <DropZone label="Observations" title="Drop the TCP .csv" hint="x, y, z and qx, qy, qz, qw" accept=".csv" files={inputs.observations} onFiles={set("observations")} />
          <DropZone label="Holdout joint states" title="Holdout joints (optional)" hint="Else the last third is held out" accept=".csv" files={inputs.holdoutJoints} onFiles={set("holdoutJoints")} />
          <DropZone label="Holdout observations" title="Holdout TCP (optional)" hint="Another trajectory" accept=".csv" files={inputs.holdoutObservations} onFiles={set("holdoutObservations")} />
          <DropZone label="Calibration" title="Calibration .json (optional)" hint="reference_in_base, observed_in_model" accept=".json" files={inputs.calibration} onFiles={set("calibration")} />
          <div className="track-tolerance-form">
            <label>
              Position tolerance (mm){" "}
              <input type="number" min="0" step="0.1" value={positionMm} onChange={(e) => setPositionMm(e.target.value)} />
            </label>
            <label>
              Angle tolerance (mrad){" "}
              <input type="number" min="0" step="0.5" value={angleMrad} onChange={(e) => setAngleMrad(e.target.value)} />
            </label>
            <button type="button" className="button primary" disabled={!ready || busy} onClick={() => void run()}>
              Compare
            </button>
          </div>
        </div>
      )}
      <div className="track-open">
        <DropZone
          label="Result"
          title="Or open a result .json"
          hint="With the .urdf, to see the arm"
          accept=".json,.urdf"
          multiple
          files={[]}
          onFiles={(files) => void openResult(files)}
        />
        <button type="button" className="button" onClick={() => void example()}>
          Show the example
        </button>
      </div>
      {busy && <p role="status">Comparing…</p>}
      {error && (
        <p className="doctor-notice" role="alert">
          {error}
        </p>
      )}
      {result && <TrackReport key={result.track.binding.recording_sha256 + result.track.report.binding} track={result.track} robot={result.robot} />}
    </main>
  );
}
