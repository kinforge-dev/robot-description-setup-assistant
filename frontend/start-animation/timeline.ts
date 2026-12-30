/** What the start screen animation shows, and when. */

const D = Math.PI / 180;

export interface Part {
  /** A model of the website, in data/models. */
  model: string;
  /** Where it stands on the floor, x and y in meters, and its turn about z. */
  at: [number, number];
  yaw: number;
  /** Colors of links, for this picture only. */
  paint?: Record<string, string>;
  /** Standing up straight. */
  neutral: Record<string, number>;
  /** Bent into the letter. */
  pose: Record<string, number>;
  letter: {
    /** In a box one high, y down. */
    path: string;
    /** Shift right and down, in letter heights, and the width of the letter. */
    box: [number, number, number];
  };
}

const UR_UP = {
  shoulder_pan_joint: 0,
  shoulder_lift_joint: -90 * D,
  elbow_joint: 0,
  wrist_1_joint: -90 * D,
  wrist_2_joint: 0,
  wrist_3_joint: 0,
};

export const SCENE = {
  camera: { fov: 34, position: [4.2, 3.6, 4.0], target: [0.12, 0.5, -0.12] },
  /** render.py colors the letters for each theme. */
  letterColor: "#000",
  letterWidth: 16,
  /** Height of a letter, as a part of the height of its robot. */
  letterSize: 1.0,
  parts: [
    {
      model: "ur3e_robotiq_2f85_pedestal_large",
      at: [-1.17, -0.74],
      yaw: 45 * D,
      neutral: UR_UP,
      pose: { ...UR_UP, elbow_joint: 125 * D, wrist_1_joint: 35 * D, wrist_2_joint: 90 * D },
      letter: { path: "M0 1 V0 H0.4 A0.25 0.25 0 0 1 0.4 0.5 H0 M0.3 0.5 L0.65 1", box: [0, 0, 0.65] },
    },
    {
      model: "crx5ia_robotiq_2f85_table_mount",
      at: [-0.95, 0.46],
      yaw: 45 * D,
      neutral: { J1: 0, J2: 0, J3: 45 * D, J4: 0, J5: -45 * D, J6: 0 },
      pose: { J2: 0, J3: -50 * D, J5: -95 * D },
      letter: { path: "M0 0 V1 H0.25 A0.5 0.5 0 0 0 0.25 0 Z", box: [0, 0, 0.75] },
    },
    {
      model: "lbr_iiwa_14_r820_mobile_base",
      at: [0.74, -0.04],
      yaw: 50 * D,
      // The source is grey. White and orange only for this picture.
      paint: {
        ...Object.fromEntries(
          ["base_link", "link_1", "link_2", "link_3", "link_5", "link_6", "link_7"].map((l) => [l, "#f0f0f0"]),
        ),
        link_4: "#f26a1b",
      },
      neutral: { joint_1: 0, joint_2: 0, joint_3: 0, joint_4: 0, joint_5: 0, joint_6: 0, joint_7: 0 },
      pose: { joint_2: 55 * D, joint_4: 118 * D, joint_6: 118 * D },
      letter: {
        path: "M0.6 0.15 C0.5 0 0.1 0 0.05 0.22 C0 0.45 0.6 0.5 0.6 0.75 C0.6 1 0.1 1 0 0.85",
        box: [0, 0, 0.6],
      },
    },
    {
      model: "ur5e_robotiq_2f85_floor_plate",
      at: [1.24, 1.03],
      yaw: 45 * D,
      neutral: UR_UP,
      pose: {
        ...UR_UP,
        shoulder_lift_joint: -58 * D,
        elbow_joint: 126 * D,
        wrist_1_joint: 112 * D,
        wrist_2_joint: 90 * D,
      },
      letter: { path: "M0 1 L0.35 0 L0.7 1 M0.13 0.62 H0.57", box: [-0.08, 0, 0.7] },
    },
  ] as Part[],
};

/** Seconds. The letters are drawn one after the other, then the robots bend. */
export const TIMING = {
  letter: 0.45,
  letterGap: 0.12,
  robotsStart: 1.9,
  robot: 1.6,
  robotGap: 0.18,
  hold: 0.6,
};

export const DURATION =
  TIMING.robotsStart + TIMING.robot + TIMING.robotGap * (SCENE.parts.length - 1) + TIMING.hold;

const ease = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
const clamp01 = (t: number) => Math.min(1, Math.max(0, t));

export function letterProgress(index: number, seconds: number): number {
  const start = index * (TIMING.letter + TIMING.letterGap);
  return ease(clamp01((seconds - start) / TIMING.letter));
}

export function framePose(part: Part, index: number, seconds: number): Record<string, number> {
  const start = TIMING.robotsStart + index * TIMING.robotGap;
  const t = ease(clamp01((seconds - start) / TIMING.robot));
  const pose: Record<string, number> = {};
  for (const name of new Set([...Object.keys(part.neutral), ...Object.keys(part.pose)])) {
    const a = part.neutral[name] ?? 0;
    const b = part.pose[name] ?? a;
    pose[name] = a + (b - a) * t;
  }
  return pose;
}
