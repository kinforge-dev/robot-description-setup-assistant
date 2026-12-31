/**
 * A problem report a person reads before saving it (#332). It holds the shape of the component
 * and the codes of its diagnostics, never its ids, names, notes, sources or file names: those can
 * be a customer's. Nothing is sent; the page only offers the file.
 */
import type { RobotDefinition } from "./robotDefinition";

export const REPORT_SCHEMA = "rdsa.issue-report";

export interface ReportInput {
  definition: RobotDefinition | null;
  diagnostics: { code: string; level: string; path?: string | null }[];
  app: { version: string; mode: "hosted" | "local"; view: string };
  note: string;
}

/**
 * The field names of RobotDefinition 1.x (schemas/robot-definition-1.schema.json; a test keeps
 * them equal). Only these, numbers and the placeholders below are kept in a report's paths.
 */
export const FIELDS = new Set(
  (
    "actuator axis center_of_mass child closed command confidence contacts coupling effort end_effector extensions formula frames geometry " +
    "grasp_force_n id inertia inertial ixx ixy ixz iyy iyz izz joint joints kind length_m license limit link links lower mass_kg material mesh " +
    "multiplier name note notes offset open origin parent path payload_kg per_finger provenance quaternion_xyzw radius_m ref reference_state " +
    "role root rpy_rad schema sha256 shape size_m source sources specifications states stroke_m transform translation_m type unit upper velocity version"
  ).split(" "),
);

const count = (values: string[]) => {
  const out: Record<string, number> = {};
  for (const v of values) out[v] = (out[v] ?? 0) + 1;
  return out;
};

/** Each id becomes its kind and place, such as link#2, so the report says where without names. */
function anonymizer(d: RobotDefinition | null) {
  const names = new Map<string, string>();
  if (d) {
    names.set(d.id, "component");
    (d.links ?? []).forEach((l, i) => names.set(l.id, `link#${i + 1}`));
    (d.joints ?? []).forEach((j, i) => names.set(j.id, `joint#${i + 1}`));
    (d.frames ?? []).forEach((f, i) => names.set(f.id, `frame#${i + 1}`));
  }
  return (path: string | null | undefined): string | null => {
    if (!path) return null;
    // Separators stay; a part is kept only when it is a number or a field name, never an id.
    return path
      .split(/([./[\]])/)
      .map((part) => {
        if (part === "" || /^[./[\]]$/.test(part)) return part;
        if (names.has(part)) return names.get(part);
        return /^\d+$/.test(part) || FIELDS.has(part) ? part : "…";
      })
      .join("");
  };
}

export function issueReport({ definition: d, diagnostics, app, note }: ReportInput) {
  const anonymize = anonymizer(d);
  const geometry = (d?.links ?? []).flatMap((l) => l.geometry ?? []);
  const extension = (path: string) => (path.match(/\.([A-Za-z0-9]+)$/)?.[1] ?? "none").toLowerCase();
  return {
    schema: REPORT_SCHEMA,
    version: "1.0",
    app,
    component: d
      ? {
          kind: d.kind,
          schema: `${d.schema} ${d.version}`,
          links: d.links?.length ?? 0,
          joints: count((d.joints ?? []).map((j) => j.type)),
          frames: d.frames?.length ?? 0,
          geometry: count(geometry.map((g) => `${g.role}:${g.shape}`)),
          mesh_formats: count(geometry.flatMap((g) => (g.mesh?.path ? [extension(g.mesh.path)] : []))),
          traced_values: Object.keys(d.provenance ?? {}).length,
        }
      : null,
    diagnostics: diagnostics.map((x) => ({ code: x.code, level: x.level, where: anonymize(x.path) })),
    note: note.trim(),
    left_out: "ids, names, notes, sources, file names, numbers and meshes of the component",
  };
}
