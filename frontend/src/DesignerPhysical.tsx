/**
 * The Robot Designer's physical inspector and gripper panel (#303): centre of mass, inertia and
 * the status of each value for a link; the aperture of a gripper with the real pad-to-pad
 * distance; and sourced values a user replaced, which can be put back.
 */
import { RotateCcw } from "lucide-react";
import { type FieldEvents, NumberField, type Quantity, SelectField, show, unitOf, type Units, VectorField } from "./DesignerInspector";
import { provenanceKey } from "./designerModel";
import { aperture, checkInertia, gripperOf, overridesOf } from "./physical";
import type { Link, RobotDefinition } from "./robotDefinition";

/** How a value was found, in words. */
export const STATUSES = [
  { value: "user", label: "Given by a user" },
  { value: "measured", label: "Measured" },
  { value: "sourced", label: "From a source" },
  { value: "derived", label: "Derived" },
  { value: "estimated", label: "Estimated" },
] as const;

export function statusOf(trace: Record<string, unknown> | undefined): string | undefined {
  if (!trace) return undefined;
  if (trace.provenance === "user") return trace.confidence === "measured" ? "measured" : "user";
  return typeof trace.provenance === "string" ? trace.provenance : undefined;
}

const TENSOR = ["ixx", "ixy", "ixz", "iyy", "iyz", "izz"] as const;

export function PhysicalFields({
  d,
  link,
  index,
  units,
  src,
  was,
  events,
  onStatus,
}: {
  d: RobotDefinition;
  link: Link;
  index: number;
  units: Units;
  src: (field: string) => string;
  was: (field: string, value: unknown, q?: Quantity) => string | null;
  events: FieldEvents;
  onStatus: (key: string, status: string) => void;
}) {
  const it = link.inertial;
  const check = checkInertia(link, index);
  const status = (field: string) => {
    const key = provenanceKey("link", link.id, field);
    const value = statusOf(d.provenance?.[key] as Record<string, unknown> | undefined);
    return (
      <SelectField
        label="Status"
        field={`status:${field}`}
        value={value}
        source={value ? "How this value was found" : "No status recorded yet: pick how this value was found"}
        options={STATUSES.map((s) => ({ value: s.value, label: s.label }))}
        unknown={!value}
        onCommit={(_f, next) => typeof next === "string" && onStatus(key, next)}
      />
    );
  };
  return (
    <div className="physical" role="group" aria-label="Physical properties">
      <h4>Mass and inertia</h4>
      <p className="field-meta">
        About the centre of mass, in the axes of its frame, in kg m². Empty is unknown; 0 is a value.
      </p>
      <NumberField label="Mass" field="inertial.mass_kg" q="mass" units={units} value={it?.mass_kg} source={src("inertial.mass_kg")} was={was("inertial.mass_kg", it?.mass_kg, "mass")} {...events} />
      {it?.mass_kg !== undefined && status("inertial.mass_kg")}
      <VectorField
        label="Centre of mass"
        field="inertial.center_of_mass.translation_m"
        q="length"
        units={units}
        value={it?.center_of_mass?.translation_m}
        source={src("inertial.center_of_mass")}
        was={was("inertial.center_of_mass.translation_m", it?.center_of_mass?.translation_m, "length")}
        {...events}
      />
      <VectorField
        label="Inertia axes, roll, pitch, yaw"
        field="inertial.center_of_mass.rpy_rad"
        q="angle"
        units={units}
        value={it?.center_of_mass?.rpy_rad}
        source={src("inertial.center_of_mass")}
        was={was("inertial.center_of_mass.rpy_rad", it?.center_of_mass?.rpy_rad, "angle")}
        {...events}
      />
      <div className="tensor">
        {TENSOR.map((k) => (
          <NumberField
            key={k}
            label={k}
            field={`inertial.inertia.${k}`}
            q="inertia"
            units={units}
            value={it?.inertia?.[k]}
            source={src(`inertial.inertia.${k}`)}
            was={was(`inertial.inertia.${k}`, it?.inertia?.[k], "inertia")}
            {...events}
          />
        ))}
      </div>
      {it?.inertia && status("inertial.inertia")}
      {check.diagnostics.map((x) => (
        <p key={x.code} className="field-error" role="alert">
          <span className="diagnostic-code">{x.code}</span> {x.message}. {x.next_action}
        </p>
      ))}
      {check.principal && !check.diagnostics.length && (
        <p className="field-meta">
          Principal moments {check.principal.moments.map((m) => m.toPrecision(4)).join(", ")} kg m²
          {check.ellipsoid ? `; the equivalent uniform ellipsoid has semi-axes ${check.ellipsoid.map((a) => show(a, "length", units)).join(", ")} ${unitOf("length", units)}` : ""}.
        </p>
      )}
    </div>
  );
}

/** Values of the selected entity that had a source before a user replaced them. */
export function Replaced({ d, prefix, units, onRevert }: { d: RobotDefinition; prefix: string; units: Units; onRevert: (key: string) => void }) {
  const kept = Object.entries(overridesOf(d)).filter(([key]) => key.startsWith(prefix));
  if (!kept.length) return null;
  // A number is shown in the unit its key names; anything else as its JSON.
  const quantityOf = (key: string): Quantity => (key.endsWith("mass_kg") ? "mass" : /\.inertia\.i/.test(key) ? "inertia" : key.endsWith("_m") ? "length" : "ratio");
  const brief = (key: string, v: unknown) => {
    if (typeof v !== "number") return JSON.stringify(v);
    const q = quantityOf(key);
    return q === "ratio" ? show(v, q, units) : `${show(v, q, units)} ${unitOf(q, units)}`;
  };
  return (
    <div className="replaced" role="group" aria-label="Replaced values">
      <h4>Replaced sourced values</h4>
      <ul>
        {kept.map(([key, o]) => (
          <li key={key}>
            <span className="mono">{key.split(".").slice(2).join(".")}</span> was <code>{brief(key, o.value)}</code>
            {o.trace?.source ? ` from ${String(o.trace.source).replace(/^source:/, "")}` : ""} ({String(o.trace?.provenance ?? "no trace")})
            <button type="button" className="button small" onClick={() => onRevert(key)}>
              <RotateCcw aria-hidden /> Put back
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The jaws at a command: the real pad-to-pad distance, each finger's joint value and what contradicts. */
export function GripperPanel({ d, units, command, onCommand }: { d: RobotDefinition; units: Units; command: number | null; onCommand: (value: number | null) => void }) {
  const spec = gripperOf(d);
  if (!spec) return null;
  if (spec.closed == null || spec.open == null || spec.per_finger == null)
    return (
      <div className="gripper" role="group" aria-label="Gripper">
        <h4>Gripper</h4>
        <p className="field-meta">The command has no closed, open or per_finger value yet, so the jaws cannot be moved.</p>
      </div>
    );
  const q: Quantity = spec.kind === "aperture" ? "length" : "angle";
  const [low, high] = [spec.closed, spec.open].sort((a, b) => a - b);
  const value = command ?? spec.closed;
  const at = aperture(d, value);
  const fmt = (v: number) => `${show(v, q, units)} ${unitOf(q, units)}`;
  return (
    <div className="gripper" role="group" aria-label="Gripper">
      <h4>Gripper</h4>
      <label className="field">
        <span className="field-label">
          {spec.kind === "aperture" ? "Aperture" : "Finger angle"} ({unitOf(q, units)})
        </span>
        <input
          type="range"
          min={low}
          max={high}
          step={(high - low) / 200 || 0.001}
          value={value}
          aria-valuetext={fmt(value)}
          onChange={(e) => onCommand(Number(e.target.value))}
        />
      </label>
      <dl className="gripper-readout">
        <dt>Command</dt>
        <dd>
          {fmt(value)}
          {at.saturated && <strong> · fully {at.saturated}</strong>}
        </dd>
        <dt>Pad to pad</dt>
        <dd>{at.padDistance === null ? "unknown" : `${show(at.padDistance, "length", units)} ${unitOf("length", units)}`}</dd>
        {Object.entries(at.values).map(([joint, v]) => {
          const type = (d.joints ?? []).find((j) => j.id === joint)?.type;
          return (
            <span key={joint} className="gripper-joint">
              <dt className="mono">{joint}</dt>
              <dd>{`${show(v, type === "prismatic" ? "length" : "angle", units)} ${unitOf(type === "prismatic" ? "length" : "angle", units)}`}</dd>
            </span>
          );
        })}
      </dl>
      {at.diagnostics.map((x) => (
        <p key={x.code} className="field-error" role="alert">
          <span className="diagnostic-code">{x.code}</span> {x.message}. {x.next_action}
        </p>
      ))}
      {command !== null && (
        <button type="button" className="button small" onClick={() => onCommand(null)}>
          Back to the reference pose
        </button>
      )}
    </div>
  );
}
