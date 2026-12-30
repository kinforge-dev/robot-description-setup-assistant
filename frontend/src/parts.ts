/**
 * The kinds of parts of an assembly, in one place (#209). rdsa/rdsa/assembly and
 * rdsa/rdsa/catalog/files.py have the same, and rdsa/test/test_parts_order.py checks that.
 */
import type { PartType, RobotConfig } from "./api";

/** From the floor up: the base, the arm on it, the gripper on the arm. */
export const FLOOR_UP: readonly PartType[] = ["base", "arm", "end_effector"];

/** The order of the ids in the id and the address of an assembly: the arm first. */
export const ID_ORDER: readonly PartType[] = ["arm", "end_effector", "base"];

/** The link of each kind of part that the next part goes on, if the catalog names none. */
export const FLANGES: Readonly<Record<PartType, string>> = {
  arm: "tool0",
  end_effector: "",
  base: "mount_point",
};

/** The id of an assembly, such as ur3_robotiq_2f85_pedestal_small. */
export function assemblyName(ids: Partial<Record<PartType, string | undefined>>): string {
  return ID_ORDER.map((type) => ids[type]).filter(Boolean).join("_");
}

/** The parts of an assembly, by kind. */
export type AssemblyParts = Partial<Record<PartType, RobotConfig>>;

/**
 * The frames of an assembly of catalog parts that the 3D view shows: the flange where each next
 * part goes, and the tool point of a gripper (#215), the link <id>_tcp of rdsa/rdsa/assembly.
 */
export function catalogFrames(parts: AssemblyParts): { link: string; kind: "flange" | "mount" }[] {
  const order = FLOOR_UP.filter((t) => parts[t]);
  const flanges = order.slice(0, -1).flatMap((type) => {
    const part = parts[type]!;
    const turned = part.flange_rpy.split(/\s+/).some((v) => Number(v) !== 0);
    const link = turned ? `${part.id}_flange` : part.flange;
    return link ? [{ link, kind: "flange" as const }] : [];
  });
  const gripper = parts.end_effector;
  return gripper?.tcp ? [...flanges, { link: `${gripper.id}_tcp`, kind: "mount" as const }] : flanges;
}

/**
 * Where a part sits on the flange below it (#218): x, y, z in mm, then roll and pitch in
 * degrees. Its yaw is its turn. rdsa/rdsa/assembly Assembly.offsets is the same.
 */
export type Offset = readonly [number, number, number, number, number];
/** By part id. */
export type Offsets = Readonly<Record<string, Offset>>;
export const NO_OFFSET: Offset = [0, 0, 0, 0, 0];
export const isMoved = (offset?: Offset) => !!offset && offset.some((v) => v !== 0);

/** How far a part may sit from its flange, in mm: as REACH_MM in rdsa/rdsa/assembly. */
export const REACH_MM = 10_000;
const NUMBER = /^\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*$/;

/** Five finite numbers, x, y and z in mm up to REACH_MM away. */
export const offsetFits = (v: unknown): v is Offset =>
  Array.isArray(v) &&
  v.length === 5 &&
  v.every((n) => typeof n === "number" && Number.isFinite(n)) &&
  v.slice(0, 3).every((n) => Math.abs(n) <= REACH_MM);

/**
 * "x,y,z,roll,pitch" in mm and degrees, or null if it is not one: as parse_offset in
 * rdsa/rdsa/assembly, which __tests__/semanticsCases.json checks.
 */
export function parseOffset(text: string): Offset | null {
  const words = text.split(",");
  if (!words.every((w) => NUMBER.test(w))) return null;
  const values = words.map(Number);
  return offsetFits(values) ? values : null;
}

/** Degrees by part id: how far a part is turned about the flange below it. */
export type Turns = Readonly<Record<string, number>>;
