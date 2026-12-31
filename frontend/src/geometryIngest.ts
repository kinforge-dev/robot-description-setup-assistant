/**
 * The browser twin of rdsa.geometry (#293): what a mesh file says about its unit, its up axis
 * and the files it needs, and the questions that stand before its size is known.
 *
 * The rules are those of rdsa/rdsa/geometry/ingest.py, checked against the same fixtures in
 * __tests__/geometryCases.json:
 * - STL and OBJ do not say their unit, so the user must; nothing is assumed.
 * - A COLLADA <unit meter> is applied once, by the viewer: its URDF scale stays 1. A unit the
 *   user also gives must agree with it. Without <unit>, the user's unit is the URDF scale.
 * - A COLLADA up axis other than Z_UP is reported. The 3D view, like urdf-loader, shows the
 *   file's x, y, z as they are (as_authored); the user turns the mesh if needed.
 */

export const MESH_UNITS: Record<string, number> = {
  m: 1,
  mm: 0.001,
  cm: 0.01,
  in: 0.0254,
};

export interface MeshReference {
  kind: "material" | "texture" | "geometry";
  target: string;
}

export interface MeshFacts {
  format: "stl" | "obj" | "dae";
  /** What a COLLADA file says, or null. */
  metresPerUnit: number | null;
  upAxis: string | null;
  references: MeshReference[];
}

export interface Question {
  code: string;
  message: string;
}

export interface UnitChoice {
  metresPerUnit: number | null;
  /** For the URDF <mesh scale>, given that the viewer applies a COLLADA <unit> itself. */
  exportScale: number | null;
  source: "caller" | "file" | "caller_and_file" | null;
  questions: Question[];
}

function format(name: string): MeshFacts["format"] | null {
  const lower = name.toLowerCase();
  if (lower.endsWith(".stl")) return "stl";
  if (lower.endsWith(".obj")) return "obj";
  if (lower.endsWith(".dae")) return "dae";
  return null;
}

/** Reads only the header facts: COLLADA asset and images, OBJ material libraries. */
export function meshFacts(name: string, text: string): MeshFacts {
  const kind = format(name);
  if (!kind)
    throw new Error(`${name}: only STL, DAE and OBJ files can be read`);
  const facts: MeshFacts = {
    format: kind,
    metresPerUnit: null,
    upAxis: null,
    references: [],
  };
  if (kind === "obj") {
    text.split(/\r?\n/).forEach((raw) => {
      const line = raw.split("#", 1)[0].trim();
      if (/^mtllib\s/.test(line)) {
        line
          .slice(6)
          .trim()
          .split(/\s+/)
          .forEach((target) =>
            facts.references.push({ kind: "material", target }),
          );
      }
    });
  }
  if (kind === "dae") {
    const doc = new DOMParser().parseFromString(text, "application/xml");
    const asset = Array.from(doc.documentElement?.children ?? []).find(
      (e) => e.localName === "asset",
    );
    const unit =
      asset && Array.from(asset.children).find((e) => e.localName === "unit");
    const meter = unit?.getAttribute("meter");
    if (meter != null) {
      const value = Number(meter);
      if (!Number.isFinite(value) || value <= 0) {
        throw new Error(
          `${name}: the COLLADA <unit meter> is not a positive number`,
        );
      }
      facts.metresPerUnit = value;
    }
    const axis =
      asset &&
      Array.from(asset.children).find((e) => e.localName === "up_axis");
    facts.upAxis = axis?.textContent?.trim() || null;
    for (const image of Array.from(doc.getElementsByTagNameNS("*", "image"))) {
      const from = Array.from(image.children).find(
        (e) => e.localName === "init_from",
      );
      const ref =
        from &&
        (Array.from(from.children).find((e) => e.localName === "ref") ?? from);
      const target = ref?.textContent?.trim();
      if (target) facts.references.push({ kind: "texture", target });
    }
  }
  return facts;
}

/** The unit of a mesh, or the questions that stand: never a default. */
export function chooseUnit(facts: MeshFacts, unit: string | null): UnitChoice {
  const questions: Question[] = [];
  if (unit != null && !(unit in MESH_UNITS)) {
    questions.push({
      code: "MESH_UNIT_UNKNOWN",
      message: `${unit} is not a length unit of a mesh`,
    });
    unit = null;
  }
  const given = unit != null ? MESH_UNITS[unit] : null;
  const file = facts.metresPerUnit;
  if (file != null) {
    if (
      given != null &&
      Math.abs(given - file) > 1e-9 * Math.max(given, file)
    ) {
      questions.push({
        code: "MESH_UNIT_CONFLICT",
        message: `the file says 1 unit is ${file} m, but the unit given is ${unit} (${given} m)`,
      });
      return {
        metresPerUnit: null,
        exportScale: null,
        source: null,
        questions,
      };
    }
    return {
      metresPerUnit: file,
      exportScale: 1,
      source: given != null ? "caller_and_file" : "file",
      questions,
    };
  }
  if (given != null)
    return {
      metresPerUnit: given,
      exportScale: given,
      source: "caller",
      questions,
    };
  if (!questions.length) {
    questions.push({
      code: "MESH_UNIT_MISSING",
      message:
        facts.format === "dae"
          ? "the length unit of the mesh is unknown: the COLLADA file has no <unit>"
          : `the length unit of the mesh is unknown: ${facts.format.toUpperCase()} files do not say it`,
    });
  }
  return { metresPerUnit: null, exportScale: null, source: null, questions };
}

function decoded(target: string): string {
  try {
    return decodeURI(target);
  } catch {
    return target; // a lone %, as in 50%.png
  }
}

/** Warnings the user should see beside the mesh: its up axis and the files it names. */
export function meshWarnings(
  facts: MeshFacts,
  present: ReadonlySet<string>,
): Question[] {
  const found: Question[] = [];
  if (facts.format === "dae" && facts.upAxis !== "Z_UP") {
    found.push({
      code: "MESH_UP_AXIS_UNCONFIRMED",
      message: facts.upAxis
        ? `The file's up axis is ${facts.upAxis}. It is shown with the file's x, y and z; turn it if it lies on its side.`
        : "The file names no up axis, which COLLADA reads as Y_UP. It is shown with the file's x, y and z; turn it if it lies on its side.",
    });
  }
  for (const ref of facts.references) {
    if (/^[a-z][a-z0-9+.-]+:/i.test(ref.target) || ref.target.startsWith("/")) {
      found.push({
        code: "MESH_EXTERNAL_REFERENCE",
        message: `The ${ref.kind} ${ref.target} is outside the files you gave. It is not fetched.`,
      });
    } else if (!present.has(decoded(ref.target).replace(/\\/g, "/"))) {
      found.push({
        code: "MESH_REFERENCE_MISSING",
        message: `The ${ref.kind} ${ref.target} that this file names is missing. The mesh is shown without it.`,
      });
    }
  }
  return found;
}
