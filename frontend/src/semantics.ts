/**
 * What a URDF means, without how it is written (#168), as rdsa/rdsa/assembly/semantics.py says it
 * on the server. __tests__/semanticsCases.json keeps the two in step (docs/assembly-spec.md).
 *
 * Two URDFs with the same answer are the same robot: the same links and joints, each link at the
 * same place from "world" with every joint at zero, the same axes, limits, mimic joints, meshes
 * and inertias.
 */
const ROOT = "world";
const DIGITS = 1e9;
export const TOLERANCE = 1e-6;

type Matrix = number[][];

export interface Geometry {
  use: string;
  shape: string | null;
  file?: string | null;
  scale?: number[];
  size?: Record<string, number[]>;
  origin: number[];
}

export interface Semantics {
  links: Record<
    string,
    {
      frame: number[] | null;
      inertial: { mass: number; origin: number[]; inertia: number[] } | null;
      geometry: Geometry[];
    }
  >;
  joints: Record<
    string,
    {
      type: string;
      parent: string | null;
      child: string | null;
      axis: number[] | null;
      limit: Record<"lower" | "upper" | "effort" | "velocity", number> | null;
      mimic: { joint: string | null; multiplier: number; offset: number } | null;
    }
  >;
}

const round = (v: number) => Math.round(v * DIGITS) / DIGITS + 0; // + 0: no -0
const numbers = (text: string | null | undefined, fallback: string) =>
  (text || fallback).trim().split(/\s+/).map(Number);
const child = (node: Element, tag: string) =>
  [...node.children].find((c) => c.tagName === tag) ?? null;
const attr = (node: Element, tag: string, key: string) => child(node, tag)?.getAttribute(key) ?? null;

function pose(origin: Element | null): Matrix {
  const [x, y, z] = numbers(origin?.getAttribute("xyz"), "0 0 0");
  const [r, p, w] = numbers(origin?.getAttribute("rpy"), "0 0 0");
  const [cr, sr, cp, sp, cy, sy] = [Math.cos(r), Math.sin(r), Math.cos(p), Math.sin(p), Math.cos(w), Math.sin(w)];
  return [
    [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr, x],
    [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr, y],
    [-sp, cp * sr, cp * cr, z],
    [0, 0, 0, 1],
  ];
}

const times = (a: Matrix, b: Matrix): Matrix =>
  a.map((_, i) => [0, 1, 2, 3].map((j) => [0, 1, 2, 3].reduce((sum, k) => sum + a[i][k] * b[k][j], 0)));

/** x, y, z, then the rotation matrix row by row. */
const frame = (m: Matrix) => [m[0][3], m[1][3], m[2][3], ...m[0].slice(0, 3), ...m[1].slice(0, 3), ...m[2].slice(0, 3)].map(round);

const originOf = (node: Element) => {
  const origin = child(node, "origin");
  return [...numbers(origin?.getAttribute("xyz"), "0 0 0"), ...numbers(origin?.getAttribute("rpy"), "0 0 0")].map(round);
};

function geometry(node: Element): Geometry {
  const shape = child(node, "geometry")?.children[0] ?? null;
  if (!shape) return { use: node.tagName, shape: null, origin: originOf(node) };
  if (shape.tagName === "mesh") {
    return {
      use: node.tagName,
      shape: "mesh",
      file: shape.getAttribute("filename"),
      scale: numbers(shape.getAttribute("scale"), "1 1 1").map(round),
      origin: originOf(node),
    };
  }
  const size = Object.fromEntries(
    [...shape.attributes]
      .map((a) => [a.name, numbers(a.value, "0").map(round)] as const)
      .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)),
  );
  return { use: node.tagName, shape: shape.tagName, size, origin: originOf(node) };
}

const compareKeys = (a: Geometry, b: Geometry) => {
  const ka = [a.use, a.shape ?? "", a.file ?? ""];
  const kb = [b.use, b.shape ?? "", b.file ?? ""];
  for (let i = 0; i < 3; i++) if (ka[i] !== kb[i]) return ka[i] < kb[i] ? -1 : 1;
  for (let i = 0; i < a.origin.length; i++) if (a.origin[i] !== b.origin[i]) return a.origin[i] - b.origin[i];
  return 0;
};

const sorted = <T>(entries: [string, T][]) =>
  Object.fromEntries(entries.sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)));

const INERTIA = ["ixx", "ixy", "ixz", "iyy", "iyz", "izz"];

export function semantics(urdf: string): Semantics {
  const robot = new DOMParser().parseFromString(urdf, "application/xml").documentElement;
  const all = (tag: string) => [...robot.children].filter((c) => c.tagName === tag);
  const joints = all("joint").map((joint) => {
    const type = joint.getAttribute("type") ?? "";
    const moves = !["fixed", "floating", "planar"].includes(type);
    const limit = child(joint, "limit");
    const mimic = child(joint, "mimic");
    return [
      joint.getAttribute("name") ?? "",
      {
        type,
        parent: attr(joint, "parent", "link"),
        child: attr(joint, "child", "link"),
        axis: moves ? numbers(attr(joint, "axis", "xyz"), "1 0 0").map(round) : null,
        limit:
          limit && (type === "revolute" || type === "prismatic")
            ? {
                lower: round(Number(limit.getAttribute("lower") ?? 0)),
                upper: round(Number(limit.getAttribute("upper") ?? 0)),
                effort: round(Number(limit.getAttribute("effort") ?? 0)),
                velocity: round(Number(limit.getAttribute("velocity") ?? 0)),
              }
            : null,
        mimic: mimic
          ? {
              joint: mimic.getAttribute("joint"),
              multiplier: round(Number(mimic.getAttribute("multiplier") ?? 1)),
              offset: round(Number(mimic.getAttribute("offset") ?? 0)),
            }
          : null,
      },
    ] as [string, Semantics["joints"][string]];
  });
  const below = new Map<string, [string, Element][]>();
  for (const joint of all("joint")) {
    const parent = attr(joint, "parent", "link");
    const name = attr(joint, "child", "link");
    if (parent !== null && name !== null) below.set(parent, [...(below.get(parent) ?? []), [name, joint]]);
  }
  const where = new Map<string, Matrix>([[ROOT, pose(null)]]);
  const todo = [ROOT];
  while (todo.length) {
    const top = todo.pop()!;
    for (const [name, joint] of below.get(top) ?? []) {
      if (where.has(name)) continue; // a cycle is for tree.ts to report
      where.set(name, times(where.get(top)!, pose(child(joint, "origin"))));
      todo.push(name);
    }
  }
  const links = all("link").map((link) => {
    const name = link.getAttribute("name") ?? "";
    const inertial = child(link, "inertial");
    return [
      name,
      {
        frame: where.has(name) ? frame(where.get(name)!) : null,
        // Not rounded: a small inertia is not none (#164).
        inertial: inertial
          ? {
              mass: Number(attr(inertial, "mass", "value") || 0),
              origin: originOf(inertial),
              inertia: INERTIA.map((k) => Number(attr(inertial, "inertia", k) || 0)),
            }
          : null,
        geometry: [...link.children]
          .filter((c) => c.tagName === "visual" || c.tagName === "collision")
          .map(geometry)
          .sort(compareKeys),
      },
    ] as [string, Semantics["links"][string]];
  });
  return { links: sorted(links), joints: sorted(joints) };
}

function compare(path: string, a: unknown, b: unknown, tolerance: number, found: string[]) {
  const isRecord = (v: unknown): v is Record<string, unknown> =>
    typeof v === "object" && v !== null && !Array.isArray(v);
  if (isRecord(a) && isRecord(b)) {
    const keys = [...new Set([...Object.keys(a), ...Object.keys(b)])].sort();
    for (const key of keys) {
      if (!(key in a) || !(key in b)) found.push(`${path}${key}: only in the ${key in a ? "first" : "second"}`);
      else compare(`${path}${key} `, a[key], b[key], tolerance, found);
    }
  } else if (Array.isArray(a) && Array.isArray(b) && a.length === b.length) {
    a.forEach((x, i) => compare(`${path}${i} `, x, b[i], tolerance, found));
  } else if (typeof a === "number" && typeof b === "number") {
    // A mass or inertia of zero is not a small one (#164).
    if (Math.abs(a - b) > tolerance || (path.includes("inertial") && (a === 0) !== (b === 0))) {
      found.push(`${path.trim()}: ${a} != ${b}`);
    }
  } else if (JSON.stringify(a) !== JSON.stringify(b)) {
    found.push(`${path.trim()}: ${JSON.stringify(a)} != ${JSON.stringify(b)}`);
  }
}

/** What differs between two answers of semantics(), such as "joints j1 axis 2: 1 != 0". */
export function differences(a: Semantics, b: Semantics, tolerance = TOLERANCE): string[] {
  const found: string[] = [];
  compare("", a, b, tolerance, found);
  return found;
}
