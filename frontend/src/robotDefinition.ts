/**
 * RobotDefinition in the browser (#292): the same checks as rdsa/rdsa/contracts/definition.py,
 * for the Robot Designer and the website, which has no server. frontend/src/__tests__/
 * definitionCases.json, written by rdsa/test/test_definition.py, keeps the two the same.
 *
 * The browser reads the canonical form only: SI numbers, as definition.to_json writes them.
 * Converting {value, unit} quantities is the job of the Python loader, the input boundary.
 * Field types (a number where a number belongs) are the JSON Schema's job:
 * schemas/robot-definition-1.schema.json.
 */
import type { Diagnostic } from "./assemblySpec";

export const SCHEMA = "rdsa.robot-definition";
export const MAJOR = 1;
const AXIS_TOLERANCE = 1e-6;
const MOVING = ["revolute", "continuous", "prismatic"];
const LIMITED = ["revolute", "prismatic"];
export const MESH_UNITS = ["cm", "in", "m", "mm"];

export type Vector3 = [number, number, number];
export interface Transform {
  translation_m: Vector3;
  rpy_rad?: Vector3;
  quaternion_xyzw?: [number, number, number, number];
}
export interface Geometry {
  id: string;
  role: "visual" | "collision" | "both";
  shape: "mesh" | "box" | "cylinder" | "sphere";
  mesh?: { path?: string; unit?: string; sha256?: string };
  size_m?: Vector3;
  radius_m?: number;
  length_m?: number;
  origin?: Transform;
}
interface Inertia {
  ixx: number;
  ixy: number;
  ixz: number;
  iyy: number;
  iyz: number;
  izz: number;
}
export interface Link {
  id: string;
  name?: string;
  geometry?: Geometry[];
  inertial?: {
    mass_kg?: number;
    center_of_mass?: Transform;
    inertia?: Inertia;
  };
}
export interface Limit {
  lower?: number;
  upper?: number;
  effort?: number;
  velocity?: number;
}
export interface Joint {
  id: string;
  name?: string;
  type: string;
  parent: string;
  child: string;
  origin?: Transform;
  axis?: Vector3;
  limit?: Limit;
  coupling?: { joint: string; multiplier: number; offset?: number };
}
export interface Frame {
  id: string;
  name?: string;
  role: string;
  link: string;
  transform?: Transform;
}
export interface RobotDefinition {
  schema?: string;
  version: string;
  id: string;
  name?: string;
  kind: string;
  root?: string;
  links?: Link[];
  joints?: Joint[];
  frames?: Frame[];
  sources?: { id: string }[];
  provenance?: Record<
    string,
    { provenance?: string; confidence?: string; source?: string; note?: string }
  >;
  extensions?: Record<string, unknown>;
}

/** Joints that would close a loop, kept as written (rdsa.authoring.explicit, #295). */
export const CLOSED_CHAIN = "rdsa.closed_chain";

export const PROFILES: Record<string, string[]> = {
  kinematic: ["kinematic"],
  geometry: ["geometry"],
  urdf: ["kinematic", "geometry", "drive"],
  planning: ["kinematic", "geometry", "drive", "collision"],
  dynamic: ["kinematic", "geometry", "drive", "inertial"],
};
const REQUIRED_FRAMES: Record<string, string[]> = {
  arm: ["mount", "flange"],
  end_effector: ["mount", "tcp"],
  tool: ["mount", "tcp"],
  base: ["mount", "flange"],
  fixture: ["mount"],
  other: ["mount"],
};
const TOP_FIELDS = [
  "schema",
  "version",
  "id",
  "name",
  "kind",
  "root",
  "links",
  "joints",
  "frames",
  "sources",
  "provenance",
  "extensions",
  "notes",
];

function error(
  code: string,
  message: string,
  extra: Partial<Diagnostic> = {},
): Diagnostic {
  return { code, severity: "error", message, ...extra };
}

function unknown(code: string, path: string, entity: string, what: string) {
  return error(code, `no ${what} has the id ${entity}`, {
    path,
    entity,
    next_action: `Name the id of a ${what} of this definition.`,
  });
}

/** Problems that make a draft unsaveable, and warnings. Empty: the draft can be saved. */
export function checkDefinition(d: RobotDefinition): Diagnostic[] {
  const major = Number(String(d.version ?? "").split(".")[0]);
  if (Number.isInteger(major) && major !== MAJOR) {
    return [
      error(
        "DEFINITION_UNSUPPORTED_VERSION",
        `this reader takes version ${MAJOR}.x`,
        {
          path: "version",
          expected: `${MAJOR}.x`,
          observed: d.version,
        },
      ),
    ];
  }
  const found: Diagnostic[] = [];
  const links = d.links ?? [];
  const joints = d.joints ?? [];
  const frames = d.frames ?? [];
  const ids = new Map<string, string>();
  for (const [collection, items] of [
    ["links", links],
    ["joints", joints],
    ["frames", frames],
  ] as const) {
    items.forEach((item, i) => {
      const where = `${collection}[${i}]`;
      if (ids.has(item.id)) {
        found.push(
          error(
            "DEFINITION_DUPLICATE_ID",
            `${ids.get(item.id)} already has the id ${item.id}`,
            {
              path: `${where}.id`,
              entity: item.id,
            },
          ),
        );
      } else ids.set(item.id, where);
    });
  }
  const sourceIds = new Set<string>();
  (d.sources ?? []).forEach((source, i) => {
    if (sourceIds.has(source.id)) {
      found.push(
        error(
          "DEFINITION_DUPLICATE_ID",
          `two sources have the id ${source.id}`,
          {
            path: `sources[${i}].id`,
            entity: source.id,
          },
        ),
      );
    }
    sourceIds.add(source.id);
  });
  const linkIds = new Set(links.map((l) => l.id));
  const byId = new Map(joints.map((j) => [j.id, j]));
  links.forEach((link, i) => {
    const seen = new Set<string>();
    (link.geometry ?? []).forEach((g, j) => {
      const where = `links[${i}].geometry[${j}]`;
      if (seen.has(g.id)) {
        found.push(
          error(
            "DEFINITION_DUPLICATE_ID",
            `${link.id} has two geometries ${g.id}`,
            {
              path: `${where}.id`,
              entity: g.id,
            },
          ),
        );
      }
      seen.add(g.id);
      found.push(...geometryShape(g, where));
    });
  });
  if (d.root != null && !linkIds.has(d.root)) {
    found.push(unknown("DEFINITION_UNKNOWN_LINK", "root", d.root, "link"));
  }
  const parents = new Map<string, number>();
  joints.forEach((joint, i) => {
    const where = `joints[${i}]`;
    for (const end of ["parent", "child"] as const) {
      if (!linkIds.has(joint[end])) {
        found.push(
          unknown(
            "DEFINITION_UNKNOWN_LINK",
            `${where}.${end}`,
            joint[end],
            "link",
          ),
        );
      }
    }
    if (joint.parent === joint.child) {
      found.push(
        error(
          "DEFINITION_CYCLE",
          `${joint.id} joins ${joint.child} to itself`,
          {
            path: `${where}.child`,
            entity: joint.id,
          },
        ),
      );
    } else if (parents.has(joint.child)) {
      found.push(
        error(
          "DEFINITION_MULTIPLE_PARENTS",
          `${joint.child} is already the child of joints[${parents.get(joint.child)}]`,
          { path: `${where}.child`, entity: joint.child },
        ),
      );
    } else parents.set(joint.child, i);
    if (joint.child === d.root) {
      found.push(
        error(
          "DEFINITION_ROOT_HAS_PARENT",
          `the root link ${joint.child} is the child of ${joint.id}`,
          {
            path: `${where}.child`,
            entity: joint.child,
          },
        ),
      );
    }
    found.push(...jointProblems(joint, where, byId));
  });
  found.push(...cycles(joints, parents));
  frames.forEach((frame, i) => {
    if (!linkIds.has(frame.link)) {
      found.push(
        unknown(
          "DEFINITION_UNKNOWN_LINK",
          `frames[${i}].link`,
          frame.link,
          "link",
        ),
      );
    }
  });
  const collections: Record<string, { id: string }[]> = {
    links,
    joints,
    frames,
  };
  for (const [key, trace] of Object.entries(d.provenance ?? {})) {
    const [top, id] = key.split(".");
    const owners = collections[top];
    if (
      owners
        ? !owners.some((item) => item.id === id)
        : !TOP_FIELDS.includes(top)
    ) {
      found.push(
        error(
          "DEFINITION_UNKNOWN_PROVENANCE_PATH",
          `${key} names nothing of this definition`,
          {
            path: `provenance.${key}`,
            entity: key,
          },
        ),
      );
    }
    const source = trace?.source;
    if (source?.startsWith("source:") && !sourceIds.has(source.slice(7))) {
      found.push(
        unknown(
          "DEFINITION_UNKNOWN_SOURCE",
          `provenance.${key}.source`,
          source.slice(7),
          "source",
        ),
      );
    }
  }
  return found;
}

function geometryShape(g: Geometry, where: string): Diagnostic[] {
  const found: Diagnostic[] = [];
  const allowed: Record<string, string[]> = {
    mesh: ["mesh"],
    box: ["size_m"],
    sphere: ["radius_m"],
    cylinder: ["radius_m", "length_m"],
  };
  for (const name of ["mesh", "size_m", "radius_m", "length_m"] as const) {
    if (g[name] != null && !allowed[g.shape].includes(name)) {
      found.push(
        error("DEFINITION_GEOMETRY_SHAPE", `a ${g.shape} has no ${name}`, {
          path: `${where}.${name}`,
          entity: g.id,
        }),
      );
    }
  }
  if (g.size_m && Math.min(...g.size_m) <= 0) {
    found.push(
      error("DEFINITION_INVALID_FIELD", "a box has positive sides", {
        path: `${where}.size_m`,
      }),
    );
  }
  if (g.mesh?.unit != null && !MESH_UNITS.includes(g.mesh.unit)) {
    found.push(
      error(
        "DEFINITION_UNKNOWN_UNIT",
        `${g.mesh.unit} is not a length unit of a mesh`,
        {
          path: `${where}.mesh.unit`,
          observed: g.mesh.unit,
          expected: MESH_UNITS,
        },
      ),
    );
  }
  return found;
}

function jointProblems(
  joint: Joint,
  where: string,
  joints: Map<string, Joint>,
): Diagnostic[] {
  const found: Diagnostic[] = [];
  if (joint.axis) {
    const norm = Math.hypot(...joint.axis);
    if (Math.abs(norm - 1) > AXIS_TOLERANCE) {
      found.push(
        error(
          "DEFINITION_AXIS_NOT_UNIT",
          `the axis of ${joint.id} has length ${norm}, not 1`,
          {
            path: `${where}.axis`,
            entity: joint.id,
          },
        ),
      );
    }
    if (joint.type === "fixed") {
      found.push({
        ...error("DEFINITION_AXIS_ON_FIXED", `${joint.id} is fixed: no axis`, {
          path: `${where}.axis`,
          entity: joint.id,
        }),
        severity: "warning",
      });
    }
  }
  const limit = joint.limit;
  if (
    limit?.lower != null &&
    limit.upper != null &&
    limit.lower > limit.upper
  ) {
    found.push(
      error(
        "DEFINITION_LIMIT_ORDER",
        `the lower limit of ${joint.id} is above its upper limit`,
        {
          path: `${where}.limit.lower`,
          entity: joint.id,
        },
      ),
    );
  }
  if (limit && joint.type === "fixed") {
    found.push({
      ...error("DEFINITION_LIMIT_ON_FIXED", `${joint.id} is fixed: no limits`, {
        path: `${where}.limit`,
        entity: joint.id,
      }),
      severity: "warning",
    });
  }
  if (joint.coupling) {
    const lead = joints.get(joint.coupling.joint);
    if (!lead) {
      found.push(
        unknown(
          "DEFINITION_UNKNOWN_JOINT",
          `${where}.coupling.joint`,
          joint.coupling.joint,
          "joint",
        ),
      );
    } else if (joint.type === "fixed" || lead.type === "fixed") {
      found.push(
        error("DEFINITION_COUPLING_FIXED", "a fixed joint cannot be coupled", {
          path: `${where}.coupling`,
          entity: joint.id,
        }),
      );
    } else {
      const chain = [joint.id];
      let here: Joint | undefined = lead;
      while (here?.coupling && !chain.includes(here.id)) {
        chain.push(here.id);
        here = joints.get(here.coupling.joint);
      }
      if (here && chain.includes(here.id)) {
        found.push(
          error(
            "DEFINITION_COUPLING_CYCLE",
            `the couplings form a loop: ${[...chain, here.id].join(" -> ")}`,
            {
              path: `${where}.coupling.joint`,
              entity: joint.id,
              observed: [...chain, here.id],
            },
          ),
        );
      }
    }
  }
  return found;
}

function cycles(joints: Joint[], parents: Map<string, number>): Diagnostic[] {
  const found: Diagnostic[] = [];
  const reported = new Set<string>();
  for (const start of parents.keys()) {
    const seen: string[] = [];
    let here: string | undefined = start;
    while (here !== undefined && parents.has(here) && !seen.includes(here)) {
      seen.push(here);
      here = joints[parents.get(here)!].parent;
    }
    if (here !== undefined && seen.includes(here) && !reported.has(here)) {
      const loop = seen.slice(seen.indexOf(here));
      loop.forEach((l) => reported.add(l));
      const index = parents.get(loop[0])!;
      found.push(
        error(
          "DEFINITION_CYCLE",
          `the joints form a loop: ${[...loop, here].join(" -> ")}`,
          {
            path: `joints[${index}].parent`,
            entity: joints[index].id,
            observed: [...loop, here],
          },
        ),
      );
    }
  }
  return found;
}

// Readiness ------------------------------------------------------------------------------

function ask(
  code: string,
  message: string,
  path: string,
  entity: string | null,
  extra: Partial<Diagnostic> = {},
) {
  return error(code, message, { path, entity, ...extra });
}

function kinematic(d: RobotDefinition): Diagnostic[] {
  const found: Diagnostic[] = [];
  const links = d.links ?? [];
  const joints = d.joints ?? [];
  const closing = d.extensions?.[CLOSED_CHAIN];
  if (Array.isArray(closing) && closing.length) {
    found.push(
      ask(
        "DEFINITION_CLOSED_CHAIN",
        "the component has a closed kinematic chain, which a tree cannot hold",
        `extensions.${CLOSED_CHAIN}`,
        null,
        { observed: closing.map((j) => (j as { id?: string }).id) },
      ),
    );
  }
  if (!links.length)
    found.push(
      ask(
        "DEFINITION_MISSING_LINKS",
        "the definition has no links",
        "links",
        null,
      ),
    );
  if (d.root == null) {
    const children = new Set(joints.map((j) => j.child));
    const roots = [
      ...new Set(links.map((l) => l.id).filter((id) => !children.has(id))),
    ].sort();
    found.push(
      ask(
        "DEFINITION_MISSING_ROOT",
        "which link is the root is not given",
        "root",
        null,
        { expected: roots },
      ),
    );
  } else {
    const reached = new Set([d.root]);
    for (let grew = true; grew;) {
      grew = false;
      for (const j of joints) {
        if (reached.has(j.parent) && !reached.has(j.child)) {
          reached.add(j.child);
          grew = true;
        }
      }
    }
    links.forEach((link, i) => {
      if (!reached.has(link.id)) {
        found.push(
          ask(
            "DEFINITION_DISCONNECTED",
            `${link.id} is not connected to the root ${d.root}`,
            `links[${i}]`,
            link.id,
          ),
        );
      }
    });
  }
  joints.forEach((joint, i) => {
    const where = `joints[${i}]`;
    if (!joint.origin)
      found.push(
        ask(
          "DEFINITION_MISSING_ORIGIN",
          `the origin of ${joint.id} is unknown`,
          `${where}.origin`,
          joint.id,
        ),
      );
    if (MOVING.includes(joint.type) && !joint.axis) {
      found.push(
        ask(
          "DEFINITION_MISSING_AXIS",
          `the axis of ${joint.id} is unknown`,
          `${where}.axis`,
          joint.id,
        ),
      );
    }
    if (LIMITED.includes(joint.type)) {
      for (const end of ["lower", "upper"] as const) {
        if (joint.limit?.[end] == null) {
          found.push(
            ask(
              "DEFINITION_MISSING_LIMIT",
              `the ${end} limit of ${joint.id} is unknown`,
              `${where}.limit.${end}`,
              joint.id,
              {
                unit: joint.type === "revolute" ? "rad" : "m",
              },
            ),
          );
        }
      }
    }
  });
  (d.frames ?? []).forEach((frame, i) => {
    if (!frame.transform) {
      found.push(
        ask(
          "DEFINITION_MISSING_TRANSFORM",
          `where ${frame.id} is on ${frame.link} is unknown`,
          `frames[${i}].transform`,
          frame.id,
        ),
      );
    }
  });
  const roles = new Set((d.frames ?? []).map((f) => f.role));
  for (const role of REQUIRED_FRAMES[d.kind] ?? ["mount"]) {
    if (!roles.has(role)) {
      found.push(
        ask(
          "DEFINITION_MISSING_FRAME",
          `a ${d.kind} needs a ${role} frame`,
          "frames",
          null,
          { expected: role },
        ),
      );
    }
  }
  return found;
}

function geometry(d: RobotDefinition): Diagnostic[] {
  const found: Diagnostic[] = [];
  (d.links ?? []).forEach((link, i) => {
    (link.geometry ?? []).forEach((g, j) => {
      const where = `links[${i}].geometry[${j}]`;
      const entity = `${link.id}.${g.id}`;
      if (!g.origin)
        found.push(
          ask(
            "DEFINITION_MISSING_ORIGIN",
            `where ${entity} sits is unknown`,
            `${where}.origin`,
            entity,
          ),
        );
      if (g.shape === "mesh") {
        if (g.mesh?.path == null)
          found.push(
            ask(
              "DEFINITION_MISSING_MESH",
              `${entity} names no mesh file`,
              `${where}.mesh.path`,
              entity,
            ),
          );
        if (g.mesh?.unit == null) {
          found.push(
            ask(
              "DEFINITION_MISSING_UNIT",
              `the length unit of the mesh of ${entity} is unknown`,
              `${where}.mesh.unit`,
              entity,
              {
                expected: MESH_UNITS,
              },
            ),
          );
        }
      }
      const needs: Record<string, ("size_m" | "radius_m" | "length_m")[]> = {
        box: ["size_m"],
        sphere: ["radius_m"],
        cylinder: ["radius_m", "length_m"],
      };
      for (const name of needs[g.shape] ?? []) {
        if (g[name] == null)
          found.push(
            ask(
              "DEFINITION_MISSING_SIZE",
              `the ${name} of ${entity} is unknown`,
              `${where}.${name}`,
              entity,
              { unit: "m" },
            ),
          );
      }
    });
  });
  return found;
}

function drive(d: RobotDefinition): Diagnostic[] {
  const found: Diagnostic[] = [];
  (d.joints ?? []).forEach((joint, i) => {
    if (!LIMITED.includes(joint.type)) return;
    const units: Record<string, string> =
      joint.type === "revolute"
        ? { effort: "N m", velocity: "rad/s" }
        : { effort: "N", velocity: "m/s" };
    for (const name of ["effort", "velocity"] as const) {
      if (joint.limit?.[name] == null) {
        found.push(
          ask(
            "DEFINITION_MISSING_LIMIT",
            `the ${name} limit of ${joint.id} is unknown`,
            `joints[${i}].limit.${name}`,
            joint.id,
            { unit: units[name] },
          ),
        );
      }
    }
  });
  return found;
}

function moved(d: RobotDefinition): Set<string> {
  const joints = d.joints ?? [];
  const moving = new Set(
    joints.filter((j) => MOVING.includes(j.type)).map((j) => j.child),
  );
  for (let grew = true; grew;) {
    grew = false;
    for (const j of joints) {
      if (moving.has(j.parent) && !moving.has(j.child)) {
        moving.add(j.child);
        grew = true;
      }
    }
  }
  return moving;
}

function collision(d: RobotDefinition): Diagnostic[] {
  const moving = moved(d);
  return (d.links ?? []).flatMap((link, i) =>
    moving.has(link.id) &&
    !(link.geometry ?? []).some((g) => g.role !== "visual")
      ? [
          ask(
            "DEFINITION_MISSING_COLLISION",
            `${link.id} moves but has no collision shape`,
            `links[${i}].geometry`,
            link.id,
          ),
        ]
      : [],
  );
}

/** Eigenvalues of a symmetric 3 x 3 tensor, ascending, as definition.principal_moments. */
export function principalMoments(t: Inertia): [number, number, number] {
  const { ixx: a, iyy: b, izz: c, ixy: xy, ixz: xz, iyz: yz } = t;
  const off = xy * xy + xz * xz + yz * yz;
  if (off === 0)
    return [a, b, c].sort((x, y) => x - y) as [number, number, number];
  const q = (a + b + c) / 3;
  const p = Math.sqrt(
    ((a - q) ** 2 + (b - q) ** 2 + (c - q) ** 2 + 2 * off) / 6,
  );
  const m = [
    [(a - q) / p, xy / p, xz / p],
    [xy / p, (b - q) / p, yz / p],
    [xz / p, yz / p, (c - q) / p],
  ];
  const det =
    m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) -
    m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0]) +
    m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]);
  const phi = Math.acos(Math.max(-1, Math.min(1, det / 2))) / 3;
  const high = q + 2 * p * Math.cos(phi);
  const low = q + 2 * p * Math.cos(phi + (2 * Math.PI) / 3);
  return [low, 3 * q - high - low, high];
}

function physical(t: Inertia): boolean {
  const [low, mid, high] = principalMoments(t);
  return low > 0 && high <= low + mid + 1e-12 * Math.max(high, 1e-300);
}

function inertial(d: RobotDefinition): Diagnostic[] {
  const found: Diagnostic[] = [];
  (d.links ?? []).forEach((link, i) => {
    if (link.id === d.root) return;
    const where = `links[${i}].inertial`;
    const it = link.inertial;
    if (it?.mass_kg == null)
      found.push(
        ask(
          "DEFINITION_MISSING_MASS",
          `the mass of ${link.id} is unknown`,
          `${where}.mass_kg`,
          link.id,
          { unit: "kg" },
        ),
      );
    if (!it?.center_of_mass)
      found.push(
        ask(
          "DEFINITION_MISSING_CENTER_OF_MASS",
          `the centre of mass of ${link.id} is unknown`,
          `${where}.center_of_mass`,
          link.id,
        ),
      );
    if (!it?.inertia)
      found.push(
        ask(
          "DEFINITION_MISSING_INERTIA",
          `the inertia of ${link.id} is unknown`,
          `${where}.inertia`,
          link.id,
          { unit: "kg m^2" },
        ),
      );
    else if (!physical(it.inertia))
      found.push(
        ask(
          "DEFINITION_INERTIA_INVALID",
          `the inertia of ${link.id} is not a physical one`,
          `${where}.inertia`,
          link.id,
          { unit: "kg m^2" },
        ),
      );
  });
  return found;
}

const FACETS: Record<string, (d: RobotDefinition) => Diagnostic[]> = {
  kinematic,
  geometry,
  drive,
  collision,
  inertial,
};

export const TARGET_PROFILES: Record<string, string> = {
  ros2_description: "urdf",
  urdf: "urdf",
  urdf_bundle: "urdf",
  xacro: "urdf",
  moveit_config: "planning",
  mjcf: "dynamic",
  sdf: "dynamic",
  usd_stage: "dynamic",
  isaac_sim_usd: "dynamic",
  isaac_lab_cfg: "dynamic",
  webots_proto: "dynamic",
  ros2_control_mock: "urdf",
  gltf_scene: "geometry",
};

/** The facts a profile (or target id) still needs: ready when the list is empty. */
export function readiness(d: RobotDefinition, profile: string): Diagnostic[] {
  const name = TARGET_PROFILES[profile] ?? profile;
  const facets = PROFILES[name];
  if (!facets) throw new Error(`no readiness profile ${profile}`);
  const questions: Diagnostic[] = [];
  const seen = new Set<string>();
  for (const facet of facets) {
    for (const q of FACETS[facet](d)) {
      const key = `${q.code} ${q.path}`;
      if (!seen.has(key)) {
        seen.add(key);
        questions.push(q);
      }
    }
  }
  return questions;
}
