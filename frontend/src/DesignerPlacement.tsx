/**
 * Where a joint origin or a frame sits (#302): the pose in a basis the user picks (parent, world
 * or local), picking on geometry, an axis from two points or a surface normal, sign reversal,
 * and the joint's subtree at its limits. Every change is a preview until applied; frameEdit.ts
 * converts it into the parent frame once.
 */
import { ArrowLeftRight, Crosshair, Move3d, Spline, Waypoints } from "lucide-react";
import { useState } from "react";
import { show, unitOf, VectorField, type FieldEvents, type Units } from "./DesignerInspector";
import { findEntity } from "./designerModel";
import {
  BASES,
  PlacementError,
  placedField,
  shownPose,
  stored,
  toStored,
  travel,
  type Basis,
  type Pose,
} from "./frameEdit";
import type { RobotDefinition, Vector3 } from "./robotDefinition";

export type PickMode = "origin" | "axis" | "normal";

export interface PlacementProps extends FieldEvents {
  definition: RobotDefinition;
  id: string;
  units: Units;
  basis: Basis;
  onBasis: (basis: Basis) => void;
  source: (field: string) => string;
  was: (field: string, value: unknown, q?: "length" | "angle") => string | null;
  picking: PickMode | null;
  onPick: (mode: PickMode | null) => void;
  /** The value the joint's subtree is shown at, or null for the reference pose. */
  shownAt: number | null;
  onShowAt: (value: number | null) => void;
  handles: boolean;
  onHandles: (on: boolean) => void;
}

const BASIS_LABEL: Record<Basis, string> = { parent: "Parent", world: "World", local: "Local" };
const BASIS_HELP: Record<Basis, string> = {
  parent: "The stored numbers: in the frame of the parent link.",
  world: "In the root link's frame. Converted into the parent frame when applied.",
  local: "A move along the entity's own axes, from where it is now.",
};

export function DesignerPlacement(props: PlacementProps) {
  const { definition: d, id, units, basis, onBasis, onPreview, onCommit, source, was, picking, onPick } = props;
  const [problem, setProblem] = useState<string | null>(null);
  const field = placedField(d, id)!;
  const found = findEntity(d, id)!;
  const quaternion = !!stored(d, id)?.quaternion_xyzw;
  const effective: Basis = quaternion ? "parent" : basis;
  const pose = shownPose(d, id, effective);

  /** The transform to store for a changed part of the shown pose, or null with the reason shown. */
  const convert = (part: keyof Pose, value: number[] | undefined): unknown | null => {
    setProblem(null);
    if (value === undefined) return effective === "parent" ? undefined : null;
    const now: Pose = pose ?? { translation_m: [0, 0, 0], rpy_rad: [0, 0, 0] };
    const next: Pose = { ...now, [part]: value as Vector3 };
    if (quaternion) return { ...stored(d, id)!, translation_m: next.translation_m };
    if (!pose && effective === "parent") {
      // Unknown so far: only what was typed. An unknown orientation is not made zero silently.
      if (part === "translation_m") return { translation_m: next.translation_m };
      return null;
    }
    try {
      return toStored(d, id, effective, next);
    } catch (e) {
      if (e instanceof PlacementError) setProblem(`${e.diagnostic.message}. ${e.diagnostic.next_action ?? ""}`);
      else throw e;
      return null;
    }
  };

  // In the parent basis the typed numbers are the stored ones: only the changed part is set, so
  // the source of the other part stays as it was.
  const direct = effective === "parent" && !quaternion && pose !== null;
  const events = (part: keyof Pose): FieldEvents => ({
    onPreview: (_f, value) => {
      if (value === null) return onPreview(field, null);
      if (direct) return onPreview(`${field}.${part}`, value);
      const t = convert(part, value as number[]);
      onPreview(field, t === null ? null : t);
    },
    onCommit: (_f, value) => {
      if (direct) return onCommit(`${field}.${part}`, value);
      const t = convert(part, value as number[] | undefined);
      if (t !== null) onCommit(field, t);
    },
  });

  const unknownRpy = pose === null || (!stored(d, id)?.rpy_rad && !quaternion && effective === "parent");
  const joint = found.kind === "joint" ? found.item : null;
  const limits = travel(d, id);
  const angular = joint?.type !== "prismatic";
  const at = (v: number) => `${show(v, angular ? "angle" : "length", units)} ${unitOf(angular ? "angle" : "length", units)}`;

  return (
    <div className="placement" aria-label={field === "origin" ? "Joint origin" : "Frame pose"} role="group">
      <div className="placement-head">
        <span className="field-label">{field === "origin" ? "Origin" : "Pose"} in</span>
        <div className="segmented small" role="radiogroup" aria-label="Basis">
          {BASES.map((b) => (
            <button key={b} type="button" role="radio" aria-checked={effective === b} disabled={quaternion && b !== "parent"} onClick={() => onBasis(b)}>
              {BASIS_LABEL[b]}
            </button>
          ))}
        </div>
      </div>
      <p className="field-meta">{BASIS_HELP[effective]}</p>
      <VectorField
        key={`t-${effective}`}
        label={effective === "local" ? "Move by" : "Position"}
        field={`${field}.translation_m`}
        q="length"
        units={units}
        value={pose?.translation_m}
        source={effective === "parent" ? source(`${field}.translation_m`) : "Shown converted; stored in the parent frame"}
        was={effective === "parent" ? was(`${field}.translation_m`, stored(d, id)?.translation_m, "length") : null}
        {...events("translation_m")}
      />
      {!quaternion && (
        <VectorField
          key={`r-${effective}`}
          label={effective === "local" ? "Turn by (roll, pitch, yaw)" : "Roll, pitch, yaw"}
          field={`${field}.rpy_rad`}
          q="angle"
          units={units}
          value={unknownRpy && effective === "parent" ? undefined : pose?.rpy_rad}
          source={effective === "parent" ? source(`${field}.rpy_rad`) : "Shown converted; stored in the parent frame"}
          was={effective === "parent" ? was(`${field}.rpy_rad`, stored(d, id)?.rpy_rad, "angle") : null}
          {...events("rpy_rad")}
        />
      )}
      {quaternion && <p className="field-meta">The orientation is given as a quaternion; this page keeps it and edits the position only.</p>}
      {problem && (
        <p className="field-error" role="alert">
          {problem}
        </p>
      )}
      <div className="placement-tools" role="toolbar" aria-label="Place with the 3D view">
        <button type="button" className="button small" aria-pressed={picking === "origin"} onClick={() => onPick(picking === "origin" ? null : "origin")}>
          <Crosshair aria-hidden /> Pick origin
        </button>
        <button type="button" className="button small" aria-pressed={props.handles} onClick={() => props.onHandles(!props.handles)} title="Drag the frame with 3D handles; the result is a preview until applied">
          <Move3d aria-hidden /> Handles
        </button>
      </div>
      {joint && joint.type !== "fixed" && (
        <>
          <div className="placement-tools" role="toolbar" aria-label="Axis">
            <button type="button" className="button small" aria-pressed={picking === "axis"} onClick={() => onPick(picking === "axis" ? null : "axis")}>
              <Waypoints aria-hidden /> Axis from two points
            </button>
            <button type="button" className="button small" aria-pressed={picking === "normal"} onClick={() => onPick(picking === "normal" ? null : "normal")}>
              <Spline aria-hidden /> Axis from a surface
            </button>
            <button
              type="button"
              className="button small"
              disabled={!joint.axis}
              onClick={() => onCommit("axis", joint.axis!.map((v) => (v === 0 ? 0 : -v)))}
              title="Reverse the sign of the axis: positive motion turns the other way"
            >
              <ArrowLeftRight aria-hidden /> Reverse axis
            </button>
          </div>
          {(joint.type === "revolute" || joint.type === "prismatic") && (
            <div className="placement-tools" role="radiogroup" aria-label="Show the subtree at">
              <span className="field-label">Show at</span>
              {[
                ["Lower", limits.min],
                ["Reference", 0],
                ["Upper", limits.max],
              ].map(([label, value]) => (
                <button
                  key={label as string}
                  type="button"
                  className="button small"
                  role="radio"
                  aria-checked={(props.shownAt ?? 0) === value}
                  disabled={value === null}
                  title={value === null ? `The ${String(label).toLowerCase()} limit is unknown` : at(value as number)}
                  onClick={() => props.onShowAt(value === 0 ? null : (value as number))}
                >
                  {label as string}
                </button>
              ))}
            </div>
          )}
        </>
      )}
      {picking && (
        <p className="field-meta" role="status">
          {picking === "origin"
            ? "Click the geometry where the origin goes."
            : picking === "axis"
              ? "Click two points on the axis, in the direction of positive motion."
              : "Click a surface: its normal becomes the axis, to confirm with Apply."}
        </p>
      )}
    </div>
  );
}
