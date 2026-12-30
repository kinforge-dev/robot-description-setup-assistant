/**
 * Compatibility badges of catalog parts (#324). rdsa/rdsa/components/compat.py computes them:
 * only an independent result whose evidence is there with its hash shows pass. A badge reports
 * the checks named, never vendor approval or a physical certification.
 */
import type { CompatibilityBadge, RobotConfig } from "./api";

/** The same as DEFAULT_PROFILES in compat.py; test_compat_profiles keeps them in step. */
export const PROFILES: readonly { id: string; label: string; short: string }[] = [
  { id: "ros2-jazzy", label: "ROS 2 Jazzy", short: "Jazzy" },
  { id: "ros2-humble", label: "ROS 2 Humble", short: "Humble" },
  { id: "mujoco", label: "MuJoCo", short: "MuJoCo" },
  { id: "isaac-sim", label: "Isaac Sim", short: "Isaac Sim" },
];

export const DISCLAIMER =
  "Badges report the checks named, on the revision and target version named. They are not vendor approval and not a physical or safety certification.";

/** Words, not only colours: what each status means. */
export const STATUS_WORDS: Record<CompatibilityBadge["status"], string> = {
  pass: "passed",
  fail: "failed",
  unknown: "unknown",
  not_run: "not run",
  stale: "stale",
  claimed: "author claim",
};

export const shortLabel = (badge: CompatibilityBadge) =>
  PROFILES.find((p) => p.id === badge.profile)?.short ?? badge.label;

/** One sentence with everything the badge stands on, for screen readers and the tooltip. */
export function badgeDetail(badge: CompatibilityBadge): string {
  const parts = [`${badge.label} ${badge.version}: ${STATUS_WORDS[badge.status]}`];
  if (badge.scenario) parts.push(`scenario ${badge.scenario}`);
  if (badge.date) parts.push(`on ${badge.date}`);
  if (badge.verifier) parts.push(`by ${badge.verifier}`);
  if (badge.revision) parts.push(`revision ${badge.revision.slice(0, 19)}`);
  if (badge.reason) parts.push(badge.reason);
  return parts.join(", ") + ".";
}

/** Whether a part passed on a profile. */
export const passedOn = (robot: RobotConfig, profile: string) =>
  !!robot.compatibility?.some((b) => b.profile === profile && b.status === "pass");

/** The profiles that any of these parts has a result for, in the order of PROFILES. */
export function testedProfiles(robots: RobotConfig[], known: readonly string[] = []): string[] {
  const seen = new Set(known);
  for (const robot of robots)
    for (const badge of robot.compatibility ?? []) seen.add(badge.profile);
  return PROFILES.map((p) => p.id).filter((id) => seen.has(id));
}
