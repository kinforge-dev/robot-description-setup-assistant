/**
 * The Robot Designer's property inspector (#301). Every field shows its value in a unit the user
 * picks, where it came from, and what it was when the definition was opened. Numbers are stored
 * in SI (decision D2 of #292): the display unit converts on the way in and out only, so switching
 * it never changes the definition. An empty number field means unknown, which a draft may be.
 */
import { DesignerAxisCandidates, type AxisPanelProps } from "./DesignerAxisCandidates";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import {
  COMPONENT,
  findEntity,
  FRAME_ROLES,
  getField,
  JOINT_TYPES,
  provenanceKey,
  type EntityKind,
} from "./designerModel";
import { GripperPanel, PhysicalFields, Replaced } from "./DesignerPhysical";
import { DesignerPlacement, type PlacementProps } from "./DesignerPlacement";
import { parentProblem } from "./frameEdit";
import { MESH_UNITS, type RobotDefinition } from "./robotDefinition";

export type LengthUnit = "m" | "mm";
export type AngleUnit = "deg" | "rad";
export interface Units {
  length: LengthUnit;
  angle: AngleUnit;
}
export type Quantity = "length" | "angle" | "mass" | "inertia" | "torque" | "force" | "angular_speed" | "speed" | "ratio";

const FIXED: Record<string, string> = {
  mass: "kg",
  inertia: "kg m²",
  torque: "N m",
  force: "N",
  angular_speed: "rad/s",
  speed: "m/s",
  ratio: "",
};

export function unitOf(q: Quantity, units: Units): string {
  if (q === "length") return units.length;
  if (q === "angle") return units.angle;
  return FIXED[q];
}
function factor(q: Quantity, units: Units): number {
  if (q === "length") return units.length === "mm" ? 1000 : 1;
  if (q === "angle") return units.angle === "deg" ? 180 / Math.PI : 1;
  return 1;
}
/** As few digits as say the value: 0.1 m shows as 0.1, not 0.1000000000000000055. */
export const show = (si: number, q: Quantity, units: Units) => String(Number((si * factor(q, units)).toPrecision(12)));
export const parse = (text: string, q: Quantity, units: Units): number | undefined | null => {
  const t = text.trim();
  if (!t) return undefined;
  const n = Number(t);
  return Number.isFinite(n) ? n / factor(q, units) : null;
};

export interface FieldEvents {
  /** A valid value being typed, shown in the 3D view until applied or cancelled; null: none. */
  onPreview: (field: string, value: unknown | null) => void;
  onCommit: (field: string, value: unknown) => void;
}

interface Common {
  label: string;
  field: string;
  source: string;
  was?: string | null;
}

function Meta({ source, was, id }: { source: string; was?: string | null; id: string }) {
  return (
    <span className="field-meta" id={id}>
      {source}
      {was != null && <span className="field-was"> · Opened as {was}</span>}
    </span>
  );
}

export function NumberField({ label, field, source, was, value, q, units, onPreview, onCommit }: Common & FieldEvents & { value: number | undefined; q: Quantity; units: Units }) {
  const initial = value === undefined ? "" : show(value, q, units);
  const [text, setText] = useState(initial);
  const id = useId();
  useEffect(() => setText(initial), [initial]);
  const parsed = parse(text, q, units);
  const changed = text !== initial;
  const error = parsed === null ? `Enter a number${unitOf(q, units) ? ` in ${unitOf(q, units)}` : ""}, or leave it empty if it is unknown.` : null;
  const apply = () => {
    onPreview(field, null);
    if (changed && !error) onCommit(field, parsed);
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key === "Enter") apply();
    if (e.key === "Escape" && changed) {
      e.stopPropagation();
      setText(initial);
      onPreview(field, null);
    }
  };
  return (
    <label className="field">
      <span className="field-label">
        {label} {unitOf(q, units) && <span className="field-unit">({unitOf(q, units)})</span>}
      </span>
      <input
        data-field={field}
        inputMode="decimal"
        value={text}
        placeholder="unknown"
        aria-invalid={!!error}
        aria-describedby={`${id}-meta${error ? ` ${id}-error` : ""}`}
        onChange={(e) => {
          setText(e.target.value);
          const next = parse(e.target.value, q, units);
          onPreview(field, next === null || e.target.value === initial ? null : (next ?? null));
        }}
        onKeyDown={onKey}
        onBlur={apply}
      />
      {error && (
        <span className="field-error" id={`${id}-error`} role="alert">
          {error}
        </span>
      )}
      <Meta source={source} was={was} id={`${id}-meta`} />
    </label>
  );
}

export function VectorField({ label, field, source, was, value, q, units, onPreview, onCommit }: Common & FieldEvents & { value: number[] | undefined; q: Quantity; units: Units }) {
  const initial = [0, 1, 2].map((i) => (value?.[i] === undefined ? "" : show(value[i], q, units)));
  const key = initial.join(" ");
  const [texts, setTexts] = useState(initial);
  const id = useId();
  const box = useRef<HTMLFieldSetElement>(null);
  useEffect(() => setTexts(key.split(" ").map((t) => t)), [key]);
  const parsed = texts.map((t) => parse(t, q, units));
  const filled = parsed.filter((p) => p !== undefined).length;
  const bad = parsed.some((p) => p === null);
  const error = bad
    ? `Enter numbers${unitOf(q, units) ? ` in ${unitOf(q, units)}` : ""}.`
    : filled && filled < 3
      ? "Enter all three values, or clear all three if it is unknown."
      : null;
  const vector = filled === 3 ? (parsed as number[]) : undefined;
  const changed = texts.join(" ") !== key;
  const apply = () => {
    onPreview(field, null);
    if (changed && !error) onCommit(field, vector);
  };
  const cancel = () => {
    setTexts(initial);
    onPreview(field, null);
  };
  return (
    <fieldset
      className="field vector"
      ref={box}
      onBlur={(e) => {
        if (!box.current?.contains(e.relatedTarget as Node)) apply();
      }}
    >
      <legend className="field-label">
        {label} {unitOf(q, units) && <span className="field-unit">({unitOf(q, units)})</span>}
      </legend>
      <div className="vector-inputs">
        {["x", "y", "z"].map((axis, i) => (
          <label key={axis}>
            <span>{axis}</span>
            <input
              data-field={`${field}.${i}`}
              inputMode="decimal"
              value={texts[i]}
              placeholder="?"
              aria-label={`${label} ${axis}`}
              aria-invalid={!!error}
              aria-describedby={`${id}-meta${error ? ` ${id}-error` : ""}`}
              onChange={(e) => {
                const next = texts.map((t, j) => (j === i ? e.target.value : t));
                setTexts(next);
                const values = next.map((t) => parse(t, q, units));
                onPreview(field, values.every((v) => typeof v === "number") && next.join(" ") !== key ? values : null);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") apply();
                if (e.key === "Escape" && changed) {
                  e.stopPropagation();
                  cancel();
                }
              }}
            />
          </label>
        ))}
      </div>
      {error && (
        <span className="field-error" id={`${id}-error`} role="alert">
          {error}
        </span>
      )}
      <Meta source={source} was={was} id={`${id}-meta`} />
    </fieldset>
  );
}

export function SelectField({ label, field, source, was, value, options, unknown, onCommit }: Common & Pick<FieldEvents, "onCommit"> & { value: string | undefined; options: { value: string; label: string }[]; unknown?: boolean }) {
  const id = useId();
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      <select
        data-field={field}
        value={value ?? ""}
        aria-describedby={`${id}-meta`}
        onChange={(e) => onCommit(field, e.target.value === "" ? undefined : e.target.value)}
      >
        {(unknown || value === undefined) && <option value="">Unknown</option>}
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
      <Meta source={source} was={was} id={`${id}-meta`} />
    </label>
  );
}

function TextField({ label, field, value, source, onCommit }: Common & Pick<FieldEvents, "onCommit"> & { value: string | undefined }) {
  const [text, setText] = useState(value ?? "");
  const id = useId();
  useEffect(() => setText(value ?? ""), [value]);
  const apply = () => {
    if (text.trim() !== (value ?? "")) onCommit(field, text.trim() || undefined);
  };
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      <input
        data-field={field}
        value={text}
        aria-describedby={`${id}-meta`}
        onChange={(e) => setText(e.target.value)}
        onBlur={apply}
        onKeyDown={(e) => {
          if (e.key === "Enter") apply();
          if (e.key === "Escape" && text !== (value ?? "")) {
            e.stopPropagation();
            setText(value ?? "");
          }
        }}
      />
      <Meta source={source} id={`${id}-meta`} />
    </label>
  );
}

interface InspectorProps extends FieldEvents {
  definition: RobotDefinition;
  baseline: RobotDefinition | null;
  selected: string;
  units: Units;
  onUnits: (units: Units) => void;
  onSelect: (id: string) => void;
  /** For placing joints and frames (#302). */
  placement: Pick<PlacementProps, "basis" | "onBasis" | "picking" | "onPick" | "shownAt" | "onShowAt" | "handles" | "onHandles">;
  /** Physical properties and the gripper (#303). */
  physical?: {
    onStatus: (key: string, status: string) => void;
    onRevert: (key: string) => void;
    command: number | null;
    onCommand: (value: number | null) => void;
  };
  /** Axis suggestions for the selected joint (#309). */
  axes?: AxisPanelProps;
}

/** What the definition says about where a value comes from. */
function sourceText(d: RobotDefinition, kind: EntityKind, id: string, field: string, value: unknown): string {
  if (value === undefined) return "Unknown: not given yet";
  // A trace of the whole value (frames.tool.transform) also says where each part came from.
  const key = provenanceKey(kind, id, field).split(".");
  let trace: Record<string, string> | undefined;
  for (let n = key.length; n > 2 && !trace; n--) trace = d.provenance?.[key.slice(0, n).join(".")] as Record<string, string> | undefined;
  if (!trace) return "No source recorded";
  const parts = [trace.provenance === "user" ? "Given by a user" : `${trace.provenance[0].toUpperCase()}${trace.provenance.slice(1)}`];
  if (trace.source) parts.push(`from ${trace.source.replace(/^source:/, "")}`);
  if (trace.formula) parts.push(`(${trace.formula})`);
  return parts.join(" ");
}

export function DesignerInspector({ definition: d, baseline, selected, units, onUnits, onSelect, onPreview, onCommit, placement, physical, axes }: InspectorProps) {
  const found = selected === COMPONENT ? null : findEntity(d, selected);
  const was = (field: string, value: unknown, q?: Quantity): string | null => {
    if (!baseline) return null;
    const before = selected === COMPONENT ? getField(baseline, field) : getField(findEntity(baseline, selected)?.item, field);
    if (JSON.stringify(before) === JSON.stringify(value)) return null;
    if (before === undefined) return "unknown";
    const one = (v: unknown) => (typeof v === "number" && q ? show(v, q, units) : String(v));
    return Array.isArray(before) ? `(${before.map(one).join(", ")})` : one(before);
  };
  const events = { onPreview, onCommit };
  const linkOptions = (d.links ?? []).map((l) => ({ value: l.id, label: l.name ? `${l.name} (${l.id})` : l.id }));

  const unitBar = (
    <div className="inspector-units" role="group" aria-label="Display units">
      <label>
        Length{" "}
        <select value={units.length} onChange={(e) => onUnits({ ...units, length: e.target.value as LengthUnit })}>
          <option value="m">m</option>
          <option value="mm">mm</option>
        </select>
      </label>
      <label>
        Angle{" "}
        <select value={units.angle} onChange={(e) => onUnits({ ...units, angle: e.target.value as AngleUnit })}>
          <option value="deg">deg</option>
          <option value="rad">rad</option>
        </select>
      </label>
    </div>
  );

  if (selected === COMPONENT) {
    return (
      <div className="inspector-body">
        <h3>Component</h3>
        <p className="inspector-id">
          id <code>{d.id}</code>
        </p>
        <TextField label="Name" field="name" value={d.name} source="Label only: the id stays" onCommit={onCommit} />
        <SelectField
          label="Kind"
          field="kind"
          value={d.kind}
          source="What the component is: it decides which frames it needs"
          options={["arm", "end_effector", "tool", "base", "fixture", "other"].map((v) => ({ value: v, label: v }))}
          onCommit={onCommit}
        />
        <SelectField label="Root link" field="root" value={d.root} source={d.root ? "The link the kinematic tree starts at" : "Unknown: not given yet"} was={was("root", d.root)} options={linkOptions} unknown onCommit={onCommit} />
        {physical && <GripperPanel d={d} units={units} command={physical.command} onCommand={physical.onCommand} />}
        {physical && <Replaced d={d} prefix="" units={units} onRevert={physical.onRevert} />}
        {unitBar}
      </div>
    );
  }
  if (!found) return <p className="inspector-body">Select a link, joint or frame to see its properties.</p>;
  const { kind, item } = found;
  const src = (field: string) => sourceText(d, kind, item.id, field, getField(item, field));
  const name = <TextField label="Name" field="name" value={item.name} source="Label only: the id and every reference stay" onCommit={onCommit} />;
  const head = (
    <>
      <h3>{kind === "link" ? "Link" : kind === "joint" ? "Joint" : "Frame"}</h3>
      <p className="inspector-id">
        id <code>{item.id}</code>
      </p>
      {name}
      {physical && <Replaced d={d} prefix={`${kind}s.${item.id}.`} units={units} onRevert={physical.onRevert} />}
    </>
  );

  if (kind === "link") {
    return (
      <div className="inspector-body">
        {head}
        {physical ? (
          <PhysicalFields d={d} link={item} index={(d.links ?? []).indexOf(item)} units={units} src={src} was={was} events={events} onStatus={physical.onStatus} />
        ) : (
          <NumberField label="Mass" field="inertial.mass_kg" q="mass" units={units} value={item.inertial?.mass_kg} source={src("inertial.mass_kg")} was={was("inertial.mass_kg", item.inertial?.mass_kg, "mass")} {...events} />
        )}
        <h4>Geometry</h4>
        {(item.geometry ?? []).length === 0 && <p className="field-meta">None yet.</p>}
        {(item.geometry ?? []).map((g, i) => (
          <div key={g.id} className="inspector-geometry">
            <p>
              <code>{g.id}</code> · {g.shape} · {g.role}
              {g.mesh?.path && (
                <>
                  {" "}
                  · <span className="mono">{g.mesh.path}</span>
                </>
              )}
            </p>
            {g.shape === "mesh" && (
              <SelectField
                label="Mesh length unit"
                field={`geometry.${i}.mesh.unit`}
                value={g.mesh?.unit}
                source={src(`geometry.${i}.mesh.unit`)}
                was={was(`geometry.${i}.mesh.unit`, g.mesh?.unit)}
                options={MESH_UNITS.map((u) => ({ value: u, label: u }))}
                unknown
                onCommit={onCommit}
              />
            )}
          </div>
        ))}
        {unitBar}
      </div>
    );
  }
  if (kind === "frame") {
    return (
      <div className="inspector-body">
        {head}
        <SelectField label="Role" field="role" value={item.role} source={src("role")} options={FRAME_ROLES.map((r) => ({ value: r, label: r }))} onCommit={onCommit} />
        <SelectField label="On link" field="link" value={item.link} source={src("link")} was={was("link", item.link)} options={linkOptions} onCommit={onCommit} />
        <DesignerPlacement definition={d} id={item.id} units={units} source={src} was={was} {...placement} {...events} />
        {unitBar}
      </div>
    );
  }
  const linear = item.type === "prismatic";
  const travel: Quantity = linear ? "length" : "angle";
  return (
    <div className="inspector-body">
      {head}
      <SelectField label="Type" field="type" value={item.type} source={src("type")} was={was("type", item.type)} options={JOINT_TYPES.map((t) => ({ value: t, label: t }))} onCommit={onCommit} />
      <SelectField label="Parent link" field="parent" value={item.parent} source={src("parent")} was={was("parent", item.parent)} options={linkOptions.filter((o) => !parentProblem(d, item.id, o.value))} onCommit={onCommit} />
      <p className="field">
        <span className="field-label">Child link</span>
        <button type="button" className="link-button" onClick={() => onSelect(item.child)}>
          {item.child}
        </button>
      </p>
      <DesignerPlacement definition={d} id={item.id} units={units} source={src} was={was} {...placement} {...events} />
      {axes && <DesignerAxisCandidates definition={d} joint={item} units={units} {...axes} />}
      {item.type !== "fixed" && (
        <VectorField label="Axis" field="axis" q="ratio" units={units} value={item.axis} source={src("axis")} was={was("axis", item.axis)} {...events} />
      )}
      {(item.type === "revolute" || item.type === "prismatic") && (
        <>
          <NumberField label="Lower limit" field="limit.lower" q={travel} units={units} value={item.limit?.lower} source={src("limit.lower")} was={was("limit.lower", item.limit?.lower, travel)} {...events} />
          <NumberField label="Upper limit" field="limit.upper" q={travel} units={units} value={item.limit?.upper} source={src("limit.upper")} was={was("limit.upper", item.limit?.upper, travel)} {...events} />
        </>
      )}
      {item.type !== "fixed" && (
        <>
          <NumberField label="Effort limit" field="limit.effort" q={linear ? "force" : "torque"} units={units} value={item.limit?.effort} source={src("limit.effort")} was={was("limit.effort", item.limit?.effort)} {...events} />
          <NumberField label="Velocity limit" field="limit.velocity" q={linear ? "speed" : "angular_speed"} units={units} value={item.limit?.velocity} source={src("limit.velocity")} was={was("limit.velocity", item.limit?.velocity)} {...events} />
        </>
      )}
      {item.coupling && (
        <p className="field">
          <span className="field-label">Follows</span>
          <button type="button" className="link-button" onClick={() => onSelect(item.coupling!.joint)}>
            {item.coupling.joint}
          </button>{" "}
          × {item.coupling.multiplier}
        </p>
      )}
      {unitBar}
    </div>
  );
}
