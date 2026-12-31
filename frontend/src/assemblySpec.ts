/**
 * AssemblySpec in the browser (#234): the same as rdsa/rdsa/contracts/spec.py and
 * manifest_v1.py, for the website, which has no server. frontend/src/__tests__/
 * specCases.json, written by rdsa/test/test_spec.py, keeps the two the same.
 *
 * A transform is the pose of a child's mount frame in its parent's attachment frame: metres, and
 * roll, pitch, yaw in radians about the fixed X, Y, Z axes, as URDF has them. assembly.json v1
 * keeps the same pose as an offset (x, y, z in mm, roll and pitch in degrees) and turn_degrees,
 * which is the yaw: used exactly once.
 */

export const SCHEMA = "rdsa.assembly-spec";
export const VERSION = "1.0";
export const MAJOR = 1;
const ORDER = ["base", "arm", "end_effector"] as const;
const REACH_MM = 10_000;
const ID = /^[a-z][a-z0-9_]*$/;
const FRAMES = ["mount", "flange", "tcp"];

export interface Diagnostic {
  code: string;
  severity: "error" | "warning" | "info";
  message: string;
  path?: string | null;
  entity?: string | null;
  expected?: unknown;
  observed?: unknown;
  unit?: string | null;
  next_action?: string | null;
}

export interface Transform {
  translation_m: [number, number, number];
  rpy_rad?: [number, number, number];
  quaternion_xyzw?: [number, number, number, number];
}

type Json = Record<string, unknown>;

const radians = (deg: number) => deg * (Math.PI / 180); // as math.radians, to the bit
const degrees = (rad: number) => rad * (180 / Math.PI);
/** From -180 up to 180, as Python's (v + 180) % 360 - 180, and never -0. */
const normal = (v: number) => ((((v + 180) % 360) + 360) % 360) - 180 + 0;

/** As Python's math.radians and x / 1000, to the last bit. */
export function transformFromV1(
  turnDegrees: number,
  offset: number[],
): Transform {
  const [x, y, z, roll, pitch] = offset;
  return {
    translation_m: [x / 1000, y / 1000, z / 1000],
    rpy_rad: [radians(roll), radians(pitch), radians(turnDegrees)],
  };
}

export function quaternion([roll, pitch, yaw]: number[]): [
  number,
  number,
  number,
  number,
] {
  const [cr, sr] = [Math.cos(roll / 2), Math.sin(roll / 2)];
  const [cp, sp] = [Math.cos(pitch / 2), Math.sin(pitch / 2)];
  const [cy, sy] = [Math.cos(yaw / 2), Math.sin(yaw / 2)];
  return [
    sr * cp * cy - cr * sp * sy,
    cr * sp * cy + sr * cp * sy,
    cr * cp * sy - sr * sp * cy,
    cr * cp * cy + sr * sp * sy,
  ];
}

export function rpy([x, y, z, w]: number[]): [number, number, number] {
  const sp = Math.max(-1, Math.min(1, 2 * (w * y - z * x)));
  if (Math.abs(sp) >= 1 - 1e-12) {
    // Pitch of +-pi/2: roll and yaw turn about one axis; put all of the turn in yaw.
    return [
      0,
      Math.sign(sp) * (Math.PI / 2),
      Math.atan2(-2 * (x * y - w * z), 1 - 2 * (x * x + z * z)),
    ];
  }
  return [
    Math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y)),
    Math.asin(sp),
    Math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z)),
  ];
}

/** The angle between two rotations in radians; q and -q are the same one. */
export function rotationAngle(a: number[], b: number[]): number {
  const dot = a.reduce((sum, v, i) => sum + v * b[i], 0);
  const c = dot < 0 ? b.map((v) => -v) : b;
  const apart = Math.hypot(...a.map((v, i) => v - c[i]));
  const together = Math.hypot(...a.map((v, i) => v + c[i]));
  return 2 * Math.atan2(apart, together);
}

export function v1FromTransform(t: Transform): [number, number[]] {
  const [roll, pitch, yaw] = t.rpy_rad ?? rpy(t.quaternion_xyzw!);
  const [x, y, z] = t.translation_m.map((v) => v * 1000 + 0);
  return [
    normal(degrees(yaw)),
    [x, y, z, normal(degrees(roll)), normal(degrees(pitch))],
  ];
}

const finite = (v: unknown): v is number =>
  typeof v === "number" && Number.isFinite(v);
const diag = (
  code: string,
  message: string,
  extra: Partial<Diagnostic> = {},
): Diagnostic => ({
  code,
  severity: "error",
  message,
  ...extra,
});

/**
 * The structure of a spec, without a catalog: version, ids, parents, frames, loops, finite
 * numbers and one rotation. The service checks the catalog parts.
 */
export function validateSpec(data: unknown): Diagnostic[] {
  if (!data || typeof data !== "object")
    return [diag("SPEC_INVALID_FIELD", "not an object")];
  const spec = data as Json;
  const version = spec.version;
  if (
    typeof version === "string" &&
    /^\d+\./.test(version) &&
    parseInt(version) !== MAJOR
  ) {
    return [
      diag("SPEC_UNSUPPORTED_VERSION", `this reader takes version ${MAJOR}.x`, {
        path: "version",
        expected: `${MAJOR}.x`,
        observed: version,
        next_action:
          "Write the spec in a version this RDSA reads, or update RDSA.",
      }),
    ];
  }
  const instances = Array.isArray(spec.instances)
    ? (spec.instances as Json[])
    : [];
  const found: Diagnostic[] = [];
  instances.forEach((instance, i) => {
    const at = `instances[${i}]`;
    if (typeof instance.id !== "string" || !ID.test(instance.id)) {
      found.push(
        diag(
          "SPEC_INVALID_FIELD",
          "an id is lower case letters, digits and _",
          {
            path: `${at}.id`,
            next_action: "Correct the value.",
          },
        ),
      );
    }
    const source = instance.source as Json | undefined;
    if (!source || !["catalog", "local"].includes(source.kind as string)) {
      found.push(
        diag("SPEC_INVALID_FIELD", "a source is of kind catalog or local", {
          path: `${at}.source`,
          next_action: "Correct the value.",
        }),
      );
    }
    found.push(
      ...transformProblems(
        instance.transform,
        `${at}.transform`,
        "transform" in instance,
      ),
    );
  });
  if (found.length) return found;
  const index = new Map<string, number>();
  instances.forEach((instance, i) => {
    const id = instance.id as string;
    if (index.has(id)) {
      found.push(
        diag(
          "SPEC_DUPLICATE_INSTANCE",
          `instances[${index.get(id)}] already has the id ${id}`,
          {
            path: `instances[${i}].id`,
            entity: id,
            next_action: "Give each instance its own id.",
          },
        ),
      );
    } else index.set(id, i);
  });
  if (found.length) return found;
  instances.forEach((instance, i) => {
    const parent = instance.parent as
      { instance: string; frame: string } | undefined;
    if (!parent) return;
    const at = `instances[${i}].parent`;
    if (!index.has(parent.instance)) {
      found.push(
        diag(
          "SPEC_UNKNOWN_PARENT",
          `no instance has the id ${parent.instance}`,
          {
            path: `${at}.instance`,
            entity: parent.instance,
            next_action: "Name the id of an instance of this spec.",
          },
        ),
      );
      return;
    }
    const owner = instances[index.get(parent.instance)!];
    const frames = new Set([
      ...FRAMES,
      ...Object.keys((owner.frames as Json) ?? {}),
    ]);
    if (!frames.has(parent.frame)) {
      found.push(
        diag("SPEC_MISSING_FRAME", `${owner.id} has no frame ${parent.frame}`, {
          path: `${at}.frame`,
          entity: owner.id as string,
          observed: parent.frame,
          expected: [...frames].sort(),
          next_action: "Attach to a frame the parent has.",
        }),
      );
    }
  });
  const reported = new Set<string>();
  for (const instance of instances) {
    const seen: string[] = [];
    let here: Json | undefined = instance;
    while (here?.parent && !seen.includes(here.id as string)) {
      seen.push(here.id as string);
      const p: string = (here.parent as { instance: string }).instance;
      here = index.has(p) ? instances[index.get(p)!] : undefined;
    }
    const id = here?.id as string | undefined;
    if (id && seen.includes(id) && !reported.has(id)) {
      const loop = seen.slice(seen.indexOf(id));
      loop.forEach((x) => reported.add(x));
      found.push(
        diag(
          "SPEC_CYCLE",
          `the parents form a loop: ${[...loop, id].join(" -> ")}`,
          {
            path: `instances[${index.get(id)}].parent`,
            entity: id,
            observed: [...loop, id],
            next_action:
              "Give one instance of the loop no parent, or another parent.",
          },
        ),
      );
    }
  }
  return found;
}

function transformProblems(
  t: unknown,
  at: string,
  given: boolean,
): Diagnostic[] {
  if (!given) {
    return [
      diag("SPEC_MISSING_FIELD", "Field required", {
        path: at,
        next_action: "Write the value out: nothing is assumed.",
      }),
    ];
  }
  const fix = { path: at, next_action: "Correct the value." };
  if (!t || typeof t !== "object")
    return [diag("SPEC_INVALID_FIELD", "a transform is an object", fix)];
  const transform = t as Json;
  const unknown = Object.keys(transform).filter(
    (k) => !["translation_m", "rpy_rad", "quaternion_xyzw"].includes(k),
  );
  if (unknown.length) {
    return unknown.map((k) =>
      diag("SPEC_UNKNOWN_FIELD", "Extra inputs are not permitted", {
        path: `${at}.${k}`,
        next_action: "Remove the field or check its spelling.",
      }),
    );
  }
  for (const [key, size] of [
    ["translation_m", 3],
    ["rpy_rad", 3],
    ["quaternion_xyzw", 4],
  ] as const) {
    const value = transform[key];
    if (value === undefined && key !== "translation_m") continue;
    if (!Array.isArray(value) || value.length !== size) {
      return [
        diag("SPEC_INVALID_FIELD", `${key} has ${size} numbers`, {
          ...fix,
          path: `${at}.${key}`,
        }),
      ];
    }
    const bad = value.findIndex((v) => !finite(v));
    if (bad >= 0) {
      return [
        diag("SPEC_NOT_FINITE", "Input should be a finite number", {
          path: `${at}.${key}[${bad}]`,
          next_action: "Give a finite number.",
        }),
      ];
    }
  }
  const r = transform.rpy_rad as number[] | undefined;
  const q = transform.quaternion_xyzw as number[] | undefined;
  if (!r && !q)
    return [
      diag(
        "SPEC_INVALID_FIELD",
        "give the rotation as rpy_rad or quaternion_xyzw",
        fix,
      ),
    ];
  if (q && Math.abs(Math.hypot(...q) - 1) > 1e-6) {
    return [
      diag("SPEC_INVALID_FIELD", "quaternion_xyzw is not of length 1", fix),
    ];
  }
  if (r && q && rotationAngle(quaternion(r), q) > 1e-9) {
    return [
      diag("SPEC_CONFLICTING_ROTATION", "rpy_rad and quaternion_xyzw differ", {
        path: at,
        next_action: "Give one rotation, or two that agree.",
      }),
    ];
  }
  return [];
}

export interface ManifestImport {
  status: "complete" | "partial" | "rejected";
  spec: Json | null;
  model_revision: string | null;
  missing: Diagnostic[];
  notes: Diagnostic[];
  source_record: Json;
}

/** What an assembly.json v1 says about the request that made it. Never invents a pin, a zero
 * offset or a part's files: they are listed as missing. */
export function importManifestV1(manifest: unknown): ManifestImport {
  const record = (
    manifest && typeof manifest === "object" ? manifest : {}
  ) as Json;
  const rejected = (
    code: string,
    message: string,
    path: string | null = null,
  ): ManifestImport => ({
    status: "rejected",
    spec: null,
    model_revision: null,
    notes: [],
    source_record: record,
    missing: [diag(code, message, { path })],
  });
  if (record.version !== 1) {
    return rejected(
      "MANIFEST_UNSUPPORTED_VERSION",
      "this importer reads version 1",
      "version",
    );
  }
  const parts = record.parts;
  if (!Array.isArray(parts) || !parts.length) {
    return rejected(
      "MANIFEST_INVALID",
      "parts is a list of at least one part",
      "parts",
    );
  }
  const packages = (record.packages ?? {}) as Record<string, Json | null>;
  const revision = (record.revision ?? null) as string | null;
  const missing: Diagnostic[] = [];
  const notes: Diagnostic[] = [];
  const instances: (Json & { _type: string })[] = [];
  const seen = new Set<string>();
  for (const [i, part] of (parts as Json[]).entries()) {
    const at = `parts[${i}]`;
    const kind = part.type as string;
    const partId = part.id as string;
    if (
      !ORDER.includes(kind as never) ||
      typeof partId !== "string" ||
      !partId
    ) {
      return rejected("MANIFEST_INVALID", "a part has a type and an id", at);
    }
    const below = instances[instances.length - 1];
    if (
      below &&
      ORDER.indexOf(kind as never) <= ORDER.indexOf(below._type as never)
    ) {
      return rejected(
        "MANIFEST_INVALID",
        "parts run from the floor up, one of each kind",
        `${at}.type`,
      );
    }
    const id = ID.test(partId) && !seen.has(partId) ? partId : kind;
    seen.add(id);
    const instance: Json & { _type: string } = { _type: kind, id };
    if (below) instance.parent = { instance: below.id, frame: "flange" };
    const turn = part.turn_degrees;
    const offset = part.offset;
    if (
      turn === undefined ||
      turn === null ||
      offset === undefined ||
      offset === null
    ) {
      instance.transform = null;
      missing.push(
        diag("MANIFEST_MISSING_TRANSFORM", `${partId} has no placement`, {
          path: at,
          entity: partId,
          next_action:
            "Give the transform of this instance in its parent's frame.",
        }),
      );
    } else if (
      !finite(turn) ||
      !Array.isArray(offset) ||
      offset.length !== 5 ||
      !offset.every(finite)
    ) {
      return rejected(
        "MANIFEST_INVALID",
        "turn_degrees is a number and offset five finite numbers",
        at,
      );
    } else if (offset.slice(0, 3).some((v) => Math.abs(v) > REACH_MM)) {
      return rejected(
        "MANIFEST_INVALID",
        `an offset is at most ${REACH_MM} mm`,
        `${at}.offset`,
      );
    } else {
      instance.transform = transformFromV1(turn, offset);
    }
    if (part.custom) {
      instance.source = { kind: "local", handle: null };
      missing.push(
        diag(
          "MANIFEST_MISSING_CUSTOM_ASSET",
          `${partId} is a part of the user's own`,
          {
            path: at,
            entity: partId,
            next_action: "Import the part's files and give its handle (#249).",
          },
        ),
      );
    } else {
      const pkg =
        typeof part.package === "string" ? packages[part.package] : null;
      const commit =
        pkg && typeof pkg.commit === "string" && pkg.commit ? pkg.commit : null;
      instance.source = {
        kind: "catalog",
        part: partId,
        ...(commit ? { revision: commit } : {}),
      };
      if (!commit) {
        notes.push({
          ...diag("SOURCE_UNPINNED", `the commit of ${partId} is not known`, {
            path: at,
            entity: partId,
          }),
          severity: "warning",
        });
      }
    }
    instances.push(instance);
  }
  const spec: Json = {
    schema: SCHEMA,
    version: VERSION,
    ...(typeof record.id === "string" && ID.test(record.id)
      ? { id: record.id }
      : {}),
    instances: instances.map(({ _type, ...rest }) => (void _type, rest)),
  };
  if (missing.length) {
    return {
      status: "partial",
      spec,
      model_revision: revision,
      missing,
      notes,
      source_record: record,
    };
  }
  const problems = validateSpec(spec);
  if (problems.length) {
    return {
      status: "rejected",
      spec: null,
      model_revision: revision,
      missing: problems,
      notes: [],
      source_record: record,
    };
  }
  return {
    status: "complete",
    spec,
    model_revision: revision,
    missing: [],
    notes,
    source_record: record,
  };
}
