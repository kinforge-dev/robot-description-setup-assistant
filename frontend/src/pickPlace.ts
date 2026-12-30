import type { RobotConfig } from "./api";
import { checkPayload, type CheckStatus } from "./payload";

/**
 * The pick-and-place screen of rdsa/rdsa/applications/pick_place.py (#326), for the browser.
 * The task is the same rdsa.pick-place-task JSON that agents give the MCP tool
 * screen_pick_place, so a task made here can be handed to an agent unchanged.
 * __tests__/pickPlaceCases.json holds the cases of rdsa/test/test_pick_place.py, which
 * __tests__/pickPlace.test.ts runs through these rules. Unknown is null, never zero; nominal
 * reach is a screen only, and wrist load and poses are never decided here.
 */
export type Vec3 = [number, number, number];
export interface Pose {
  xyz: Vec3;
  rpy?: Vec3 | null; // null: the orientation is not given
}
export interface Waypoint {
  id: string;
  kind: "approach" | "pick" | "retreat" | "place";
  frame: "tcp" | "workpiece";
  pose: Pose;
  tolerance?: { position?: number | null; orientation?: number | null } | null;
  surface?: string | null;
  stack_level?: number | null;
}
export interface PickPlaceTask {
  schema?: "rdsa.pick-place-task";
  version?: string;
  id?: string | null;
  units?: { length?: "m" | "mm"; angle?: "rad" | "deg" };
  workpiece?: { mass_kg?: number | null; grasp?: Pose | null; size?: Vec3 | null };
  tool?: {
    gripper?: string | null;
    mass_kg?: number | null;
    rated_payload_kg?: number | null;
    tcp?: Pose | null;
  };
  adapters?: { id: string; mass_kg?: number | null }[];
  bases?: { id: string; pose: Pose; note?: string }[];
  surfaces?: { id: string; top_z: number; note?: string }[];
  waypoints?: Waypoint[];
  arm?: { axes?: number | null; collaborative?: boolean | null; brands?: string[] };
  notes?: string;
}

/** x, y, z, then the rotation matrix by rows. */
export type Pose12 = number[];

export interface ScreenCheck {
  id: string;
  status: CheckStatus;
  required: boolean;
  summary: string;
  codes: string[];
}
export interface BaseResult {
  base: string;
  status: CheckStatus;
  worstWaypoint: string | null;
  radialM: number | null;
  unknown: string[];
}
export interface ScreenedArm {
  id: string;
  name: string;
  status: "candidate" | "incomplete" | "excluded";
  ratedPayloadKg: number | null;
  reachMm: number | null;
  checks: ScreenCheck[];
  bases: BaseResult[];
}
export interface Clarification {
  field: string;
  question: string;
  unit: string | null;
  blocks: string[];
}
export interface Screen {
  carriedLowerBoundKg: number;
  missingTerms: string[];
  gripper: CheckStatus;
  candidates: ScreenedArm[];
  excluded: ScreenedArm[];
  question: Clarification | null;
  clarifications: Clarification[];
  flangeInWorld: Record<string, Pose12 | null>;
  tcpInWorld: Record<string, Pose12 | null>;
}

const EPSILON_M = 1e-9;
const known = (v?: number | null) => (v && v > 0 ? v : null);
const given = (v?: number | null): v is number => v !== null && v !== undefined;

function rpyMatrix([r, p, y]: Vec3): number[] {
  const [cr, sr, cp, sp, cy, sy] = [
    Math.cos(r), Math.sin(r), Math.cos(p), Math.sin(p), Math.cos(y), Math.sin(y),
  ];
  return [
    cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr,
    sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr,
    -sp, cp * sr, cp * cr,
  ];
}

export function compose(a: Pose12, b: Pose12): Pose12 {
  const ra = a.slice(3);
  const rb = b.slice(3);
  const r: number[] = [];
  for (let i = 0; i < 3; i++)
    for (let j = 0; j < 3; j++) {
      let sum = 0;
      for (let k = 0; k < 3; k++) sum += ra[i * 3 + k] * rb[k * 3 + j];
      r.push(sum);
    }
  const t = [0, 1, 2].map((i) => {
    let sum = a[i];
    for (let k = 0; k < 3; k++) sum += ra[i * 3 + k] * b[k];
    return sum;
  });
  return [...t, ...r];
}

export function inverse(a: Pose12): Pose12 {
  const r = a.slice(3);
  const rt = [0, 1, 2].flatMap((i) => [0, 1, 2].map((j) => r[j * 3 + i]));
  const t = [0, 1, 2].map((i) => {
    let sum = 0;
    for (let k = 0; k < 3; k++) sum -= rt[i * 3 + k] * a[k];
    return sum;
  });
  return [...t, ...rt];
}

const full = (pose: Pose): Pose12 | null =>
  pose.rpy ? [...pose.xyz, ...rpyMatrix(pose.rpy)] : null;

/** The same task in metres and radians: 850 / 1000 is exactly 0.85, as in Python. */
export function toSi(task: PickPlaceTask): PickPlaceTask {
  const mm = task.units?.length === "mm";
  const deg = task.units?.angle === "deg";
  const len = (v: number) => (mm ? v / 1000 : v);
  const ang = (v: number) => (deg ? (v * Math.PI) / 180 : v);
  const pose = (p: Pose): Pose => ({
    xyz: p.xyz.map(len) as Vec3,
    rpy: p.rpy ? (p.rpy.map(ang) as Vec3) : null,
  });
  return {
    ...task,
    units: { length: "m", angle: "rad" },
    workpiece: task.workpiece && {
      ...task.workpiece,
      grasp: task.workpiece.grasp ? pose(task.workpiece.grasp) : null,
      size: task.workpiece.size ? (task.workpiece.size.map(len) as Vec3) : null,
    },
    tool: task.tool && { ...task.tool, tcp: task.tool.tcp ? pose(task.tool.tcp) : null },
    bases: task.bases?.map((b) => ({ ...b, pose: pose(b.pose) })),
    surfaces: task.surfaces?.map((s) => ({ ...s, top_z: len(s.top_z) })),
    waypoints: task.waypoints?.map((w) => ({
      ...w,
      pose: pose(w.pose),
      tolerance: w.tolerance && {
        position: given(w.tolerance.position) ? len(w.tolerance.position) : null,
        orientation: given(w.tolerance.orientation) ? ang(w.tolerance.orientation) : null,
      },
    })),
  };
}

export function normalize(task: PickPlaceTask) {
  const si = toSi(task);
  const tool = si.tool?.tcp ? full(si.tool.tcp) : null;
  const grasp = si.workpiece?.grasp ? full(si.workpiece.grasp) : null;
  const tcp: Record<string, Pose12 | null> = {};
  const flange: Record<string, Pose12 | null> = {};
  const missing: Record<string, string[]> = {};
  (si.waypoints ?? []).forEach((w, i) => {
    const lacks: string[] = [];
    const at = full(w.pose);
    if (!at) lacks.push(`waypoints[${i}].pose.rpy`);
    if (w.frame === "workpiece" && !grasp)
      lacks.push(si.workpiece?.grasp ? "workpiece.grasp.rpy" : "workpiece.grasp");
    tcp[w.id] = lacks.length ? null : w.frame === "tcp" ? at : compose(at!, grasp!);
    if (!tool) lacks.push(si.tool?.tcp ? "tool.tcp.rpy" : "tool.tcp");
    flange[w.id] = lacks.length ? null : compose(tcp[w.id]!, inverse(tool!));
    missing[w.id] = lacks;
  });
  return { si, tcp, flange, missing };
}

type Part = Pick<RobotConfig, "id" | "display_name" | "type" | "category" | "specifications">;

function reachScreen(
  norm: ReturnType<typeof normalize>,
  part: Part,
): { check: ScreenCheck; bases: BaseResult[] } {
  const { si } = norm;
  const make = (status: CheckStatus, summary: string, codes: string[] = []) => ({
    id: "reach_screen", status, required: true, summary, codes,
  });
  if (!si.waypoints?.length)
    return { check: make("not_run", "the task has no waypoints", ["TASK_WAYPOINTS_MISSING"]), bases: [] };
  if (!si.bases?.length)
    return { check: make("not_run", "no base pose is given", ["TASK_BASE_MISSING"]), bases: [] };
  const reach = known(part.specifications.reach_mm);
  if (reach === null)
    return { check: make("unknown", "the reach is not known", ["TASK_ARM_REACH_UNKNOWN"]), bases: [] };
  const nominal = reach / 1000;
  const tool = si.tool?.tcp;
  const offset = tool ? Math.hypot(...tool.xyz) : null;
  const bases: BaseResult[] = si.bases.map((b) => {
    const toBase = inverse(full(b.pose)!);
    let worst: [number, string] | null = null;
    let failed: [number, string] | null = null;
    const unknown: string[] = [];
    for (const w of si.waypoints!) {
      const f = norm.flange[w.id];
      const t = norm.tcp[w.id];
      let radial: number;
      let exact: boolean;
      if (f) {
        const p = compose(toBase, f);
        [radial, exact] = [Math.hypot(p[0], p[1]), true];
      } else if (offset !== null && (t || w.frame === "tcp")) {
        const point = t ?? [...w.pose.xyz, 1, 0, 0, 0, 1, 0, 0, 0, 1];
        const p = compose(toBase, point);
        [radial, exact] = [Math.max(0, Math.hypot(p[0], p[1]) - offset), false];
      } else {
        unknown.push(w.id);
        continue;
      }
      if (radial > nominal + EPSILON_M) {
        if (!failed || radial > failed[0]) failed = [radial, w.id];
      } else if (exact) {
        if (!worst || radial > worst[0]) worst = [radial, w.id];
      } else unknown.push(w.id);
    }
    const status: CheckStatus = failed ? "fail" : unknown.length ? "unknown" : "pass";
    const at = failed ?? worst;
    return { base: b.id, status, worstWaypoint: at?.[1] ?? null, radialM: at?.[0] ?? null, unknown };
  });
  const statuses = bases.map((b) => b.status);
  const best: CheckStatus = statuses.includes("pass")
    ? "pass"
    : statuses.includes("unknown")
      ? "unknown"
      : "fail";
  const summary = {
    pass: `every waypoint within the nominal ${nominal} m from a base; a screen, not reachability`,
    fail: `beyond the nominal ${nominal} m from every base`,
    unknown: "not decided without the complete tool and target poses",
    not_run: "",
  }[best];
  const codes = best === "fail" ? ["TASK_REACH_EXCEEDED"] : best === "unknown" ? ["TASK_POSE_INPUT_MISSING"] : [];
  return { check: make(best, summary, codes), bases };
}

const QUESTIONS: Record<string, [string, string | null]> = {
  "workpiece.mass_kg": ["What is the mass of the workpiece?", "kg"],
  "tool.mass_kg": ["What is the mass of the tool, as mounted?", "kg"],
  "tool.tcp": [
    "Where is the TCP in the flange frame, adapters included: x, y, z and roll, pitch, yaw?",
    "length, angle",
  ],
  "workpiece.grasp": [
    "Where is the TCP in the workpiece frame while it is held: x, y, z and roll, pitch, yaw?",
    "length, angle",
  ],
  bases: ["Where can the arm's base be, in world: x, y, z and yaw?", "length, angle"],
  waypoints: ["Which poses must the TCP take: approach, pick, retreat and place?", "length, angle"],
};
const ORDER = Object.keys(QUESTIONS);

function clarification(task: PickPlaceTask, field: string, blocks: string[]): Clarification {
  const units = `${task.units?.length ?? "m"} and ${task.units?.angle ?? "rad"}`;
  const index = () => Number(field.split("[")[1].split("]")[0]);
  if (QUESTIONS[field]) {
    const [question, unit] = QUESTIONS[field];
    return { field, question, unit: unit?.replace("length, angle", units) ?? null, blocks };
  }
  if (field.startsWith("adapters[")) {
    const adapter = task.adapters![index()];
    return { field, question: `What is the mass of the adapter ${adapter.id}?`, unit: "kg", blocks };
  }
  if (field.startsWith("waypoints[") && field.endsWith(".rpy")) {
    const w = task.waypoints![index()];
    return {
      field,
      question: `Which orientation must the ${w.frame} have at ${w.id} (${w.kind}): roll, pitch, yaw, and how far may it differ?`,
      unit: task.units?.angle ?? "rad",
      blocks,
    };
  }
  if (field.endsWith(".rpy")) {
    const base = clarification(task, field.slice(0, -4), blocks);
    return {
      ...base,
      field,
      question: base.question.replace("x, y, z and roll, pitch, yaw", "roll, pitch and yaw"),
      unit: task.units?.angle ?? "rad",
    };
  }
  return { field, question: `What is ${field}?`, unit: null, blocks };
}

function termField(task: PickPlaceTask, term: string): string {
  if (term === "mass of the workpiece") return "workpiece.mass_kg";
  const i = (task.adapters ?? []).findIndex((a) => term === `mass of ${a.id}`);
  return i >= 0 ? `adapters[${i}].mass_kg` : "tool.mass_kg";
}

/** Every arm of the parts against the task. Mirrors rdsa.applications.pick_place.screen. */
export function screenTask(task: PickPlaceTask, parts: Part[]): Screen {
  const norm = normalize(task);
  const byId = new Map(parts.map((p) => [p.id, p]));
  const tool = task.tool ?? {};
  let gripperPart = tool.gripper ? byId.get(tool.gripper) : undefined;
  if (gripperPart && gripperPart.type !== "end_effector") gripperPart = undefined;
  const mass = given(tool.mass_kg) ? tool.mass_kg : known(gripperPart?.specifications.weight_kg);
  const rating = given(tool.rated_payload_kg)
    ? tool.rated_payload_kg
    : known(gripperPart?.specifications.payload_kg);
  const toolName = tool.gripper || "the tool";
  const adapters = (task.adapters ?? []).map((a) => ({ id: a.id, mass_kg: a.mass_kg ?? null }));
  const workpiece = task.workpiece?.mass_kg ?? null;
  const held = checkPayload({
    gripper: toolName,
    gripper_rated_payload_kg: rating,
    tool_mass_kg: mass,
    adapters,
    workpiece_mass_kg: workpiece,
  });
  const gripper = held.checks.find((c) => c.id === "gripper_payload")!.status;

  const arms: ScreenedArm[] = [];
  for (const part of parts) {
    if (part.type !== "arm") continue;
    const s = part.specifications;
    const checks: ScreenCheck[] = [];
    const want = task.arm ?? {};
    if (given(want.axes)) {
      const status: CheckStatus = !s.degrees_of_freedom
        ? "unknown"
        : s.degrees_of_freedom === want.axes ? "pass" : "fail";
      checks.push({
        id: "filter:axes", status, required: true,
        summary: `${s.degrees_of_freedom || "unknown"} axes, the task asks for ${want.axes}`,
        codes: status === "fail" ? ["TASK_ARM_AXES"] : [],
      });
    }
    if (want.collaborative) {
      const status: CheckStatus = s.collaborative ? "pass" : "fail";
      checks.push({
        id: "filter:collaborative", status, required: true,
        summary: s.collaborative ? "collaborative" : "not listed as collaborative",
        codes: status === "fail" ? ["TASK_ARM_NOT_COLLABORATIVE"] : [],
      });
    }
    if (want.brands?.length) {
      const status: CheckStatus = want.brands.includes(part.category) ? "pass" : "fail";
      checks.push({
        id: "filter:brand", status, required: true, summary: `brand ${part.category}`,
        codes: status === "fail" ? ["TASK_ARM_BRAND"] : [],
      });
    }
    const armRating = known(s.payload_kg);
    const result = checkPayload({
      arm: part.id,
      arm_rated_payload_kg: armRating,
      gripper: toolName,
      tool_mass_kg: mass,
      adapters,
      workpiece_mass_kg: workpiece,
    });
    const arm = result.checks.find((c) => c.id === "arm_payload")!;
    const bound = result.carried_lower_bound_kg;
    checks.push({
      id: "arm_payload", status: arm.status, required: true, codes: arm.codes,
      summary: {
        pass: `${bound} kg carried, ${armRating} kg rated`,
        fail: `at least ${bound} kg, rated ${armRating} kg`,
        unknown: armRating === null
          ? "the rated payload is not known"
          : `at least ${bound} kg of ${armRating} kg; not known: ${result.missing_terms.join(", ")}`,
        not_run: "no arm",
      }[arm.status],
    });
    const reach = reachScreen(norm, part);
    checks.push(reach.check);
    checks.push({
      id: "wrist_load", status: "unknown", required: false, codes: ["TASK_WRIST_LOAD_UNKNOWN"],
      summary: "moments at the flange are not checked: the catalog has no wrist load diagram",
    });
    checks.push({
      id: "pose_study", status: "not_run", required: false, codes: [],
      summary: "inverse kinematics, joint limits and collisions are not run by this screen",
    });
    const status = checks.some((c) => c.status === "fail")
      ? "excluded"
      : checks.some((c) => c.required && c.status !== "pass")
        ? "incomplete"
        : "candidate";
    arms.push({
      id: part.id, name: part.display_name, status, ratedPayloadKg: armRating,
      reachMm: known(s.reach_mm), checks, bases: reach.bases,
    });
  }
  const rank = { candidate: 0, incomplete: 1, excluded: 2 };
  const kept = arms.filter((a) => a.status !== "excluded").sort((a, b) => rank[a.status] - rank[b.status]);

  const blocks = new Map<string, Set<string>>();
  const need = (field: string, who?: string) => {
    if (!blocks.has(field)) blocks.set(field, new Set());
    if (who) blocks.get(field)!.add(who);
  };
  for (const c of kept)
    for (const check of c.checks) {
      if (!check.required || (check.status !== "unknown" && check.status !== "not_run")) continue;
      if (check.id === "arm_payload")
        for (const term of held.missing_terms) need(termField(task, term), c.id);
      if (check.id === "reach_screen") {
        if (!task.waypoints?.length) need("waypoints", c.id);
        else if (!task.bases?.length) need("bases", c.id);
        for (const r of c.bases) for (const w of r.unknown) for (const f of norm.missing[w]) need(f, c.id);
      }
    }
  for (const w of task.waypoints ?? []) for (const f of norm.missing[w.id]) need(f);
  if (!given(task.workpiece?.mass_kg)) need("workpiece.mass_kg");
  const rootOf = (field: string) => {
    const root = field.endsWith(".rpy") ? field.slice(0, -4) : field;
    return root.startsWith("adapters[") ? "tool.mass_kg" : root.startsWith("waypoints[") ? "waypoints" : root;
  };
  const order = (field: string) => {
    const i = ORDER.indexOf(rootOf(field));
    return i < 0 ? ORDER.length : i;
  };
  // Python sorts strings by code point; so does this comparison.
  const byCodePoint = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);
  const fields = [...blocks.keys()].sort(
    (a, b) => blocks.get(b)!.size - blocks.get(a)!.size || order(a) - order(b) || byCodePoint(a, b),
  );
  const clarifications = fields.map((f) => clarification(task, f, [...blocks.get(f)!].sort(byCodePoint)));
  return {
    carriedLowerBoundKg: held.carried_lower_bound_kg,
    missingTerms: held.missing_terms,
    gripper,
    candidates: kept,
    excluded: arms.filter((a) => a.status === "excluded"),
    question: clarifications[0] ?? null,
    clarifications,
    flangeInWorld: norm.flange,
    tcpInWorld: norm.tcp,
  };
}
