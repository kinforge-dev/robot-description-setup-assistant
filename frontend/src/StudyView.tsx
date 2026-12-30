import { useState } from "react";
import { degrees, witnessOf, type PoseStudy, type StudySample } from "./poseStudy";

const CYCLE = { pass: "Sampled clear", fail: "Fails", unknown: "Unknown", not_run: "Not run" };
const fmt = (v: number | null | undefined, digits = 3) =>
  v === null || v === undefined ? "–" : v.toFixed(digits);

function Witness({ sample }: { sample: StudySample }) {
  return (
    <dl className="study-witness" aria-label={`Witness at ${sample.waypoint}`}>
      <dt>Waypoint</dt>
      <dd>
        {sample.waypoint} ({sample.status.replace("_", " ")})
      </dd>
      {sample.q && (
        <>
          <dt>Joints (deg)</dt>
          <dd className="mono">{degrees(sample.q).join(", ")}</dd>
          <dt>Independent FK residual</dt>
          <dd className="mono">
            {fmt(sample.fk_position_residual_m, 6)} m, {fmt(sample.fk_orientation_residual_rad, 6)} rad
          </dd>
          <dt>Joint margin</dt>
          <dd className="mono">{fmt(sample.joint_margin)} rad</dd>
          <dt>Manipulability</dt>
          <dd className="mono">
            {fmt(sample.manipulability, 4)}
            {sample.near_singular ? " (near singular)" : ""}
          </dd>
          <dt>Collision at this state</dt>
          <dd>
            {sample.collision === "unknown"
              ? "Unknown: no collision model"
              : sample.contacts.length
                ? `Touches ${sample.contacts.join(", ")}`
                : "None of the modelled obstacles"}
          </dd>
        </>
      )}
      {sample.reason && (
        <>
          <dt>Reason</dt>
          <dd>{sample.reason}</dd>
        </>
      )}
    </dl>
  );
}

/** Coverage per base side by side, and one witness configuration to inspect (#327). */
export function StudyView({ study }: { study: PoseStudy }) {
  const [picked, setPicked] = useState<{ base: string; key: string } | null>(null);
  const bases = study.coverage.map((c) => c.base);
  const shown =
    picked && study.samples.find((s) => s.key === picked.key && s.base === picked.base);
  return (
    <section className="study" aria-label={`Pose study of ${study.arm}`}>
      <h3>
        Pose study of {study.arm}
      </h3>
      <p className="pose-note">
        {study.settings.solver}, {study.settings.seeds} seeds from seed {study.settings.seed},{" "}
        {study.settings.time_budget_s} s per pose. Collisions:{" "}
        {study.collision_backend ?? "not modelled, so unknown"}.
      </p>
      <table className="study-table">
        <thead>
          <tr>
            <th scope="col">Base</th>
            {bases.map((b) => (
              <th key={b} scope="col">
                {b}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr>
            <th scope="row">Feasible poses</th>
            {study.coverage.map((c) => (
              <td key={c.base}>
                {c.feasible} of {c.total}
                {c.skipped.length ? `, ${c.skipped.length} skipped` : ""}
              </td>
            ))}
          </tr>
          <tr>
            <th scope="row">Worst joint margin</th>
            {study.coverage.map((c) => (
              <td key={c.base} className="mono">
                {fmt(c.worst_margin)} rad
              </td>
            ))}
          </tr>
          <tr>
            <th scope="row">First failing waypoint</th>
            {study.coverage.map((c) => (
              <td key={c.base}>{c.failing_waypoint ?? "–"}</td>
            ))}
          </tr>
          <tr>
            <th scope="row">Cycle</th>
            {study.coverage.map((c) => (
              <td key={c.base} className={`cycle ${c.cycle}`}>
                {CYCLE[c.cycle]}
              </td>
            ))}
          </tr>
          <tr>
            <th scope="row">Moves between waypoints</th>
            {study.coverage.map((c) => {
              const moves = study.transitions.filter((t) => t.base === c.base);
              const blocked = moves.find((t) => t.status === "fail");
              return (
                <td key={c.base}>
                  {!blocked && moves.some((t) => t.status === "not_run")
                    ? "not checked: a waypoint has no configuration"
                    : blocked
                    ? `${blocked.start} to ${blocked.end} blocked at ${Math.round((blocked.blocked_at ?? 0) * 100)}% by ${blocked.contacts.join(", ")}`
                    : `${moves.filter((t) => t.status === "pass").length} of ${moves.length} sampled clear`}
                </td>
              );
            })}
          </tr>
          <tr>
            <th scope="row">Witness</th>
            {study.coverage.map((c) => {
              const w = witnessOf(study, c.base);
              return (
                <td key={c.base}>
                  {w && (
                    <button
                      type="button"
                      className="button"
                      aria-pressed={picked?.key === w.key && picked.base === c.base}
                      onClick={() => setPicked({ base: c.base, key: w.key })}
                    >
                      Inspect {w.waypoint}
                    </button>
                  )}
                </td>
              );
            })}
          </tr>
        </tbody>
      </table>
      {shown && <Witness sample={shown} />}
      <ul className="pose-note study-limits">
        {study.limitations.map((l) => (
          <li key={l}>{l}</li>
        ))}
        <li>Not a deployment recommendation: the manufacturer's and commissioning review remain.</li>
      </ul>
    </section>
  );
}
