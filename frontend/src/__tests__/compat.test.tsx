import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { CompatibilityBadge, RobotConfig } from "../api";
import { badgeDetail, passedOn, testedProfiles } from "../compat";
import { matches } from "../hosted";
import { RobotCard } from "../RobotCard";

const badges: CompatibilityBadge[] = [
  { profile: "ros2-jazzy", label: "ROS 2 Jazzy", status: "pass", version: "jazzy",
    date: "2026-12-30", scenario: "build-and-launch", verifier: "rdsa-verify 1.0",
    revision: "sha256:0123456789abcdef0123" },
  { profile: "mujoco", label: "MuJoCo", status: "fail", version: "3", date: "2026-12-30",
    scenario: "pose-parity" },
  { profile: "isaac-sim", label: "Isaac Sim", status: "not_run", version: "4.5",
    reason: "no result for this revision" },
];

const arm = (compatibility?: CompatibilityBadge[]): RobotConfig => ({
  id: "ur5e",
  display_name: "UR5e",
  category: "universal_robots",
  type: "arm",
  description: "",
  specifications: {
    degrees_of_freedom: 6, payload_kg: 5, reach_mm: 850, weight_kg: 20.6,
    repeatability_mm: 0.03, collaborative: true,
  },
  flange: "tool0",
  flange_rpy: "0 0 0",
  tcp: "",
  compatibility,
});

describe("compatibility badges (#324)", () => {
  it("show each profile in words, with its details for screen readers", () => {
    render(<RobotCard robot={arm(badges)} selected={false} onSelect={() => {}} />);
    expect(screen.getByText("Jazzy passed")).toBeTruthy();
    expect(screen.getByText("MuJoCo failed")).toBeTruthy();
    expect(screen.getByText("Isaac Sim not run")).toBeTruthy();
    const button = screen.getByRole("button");
    expect(button.textContent).toContain(
      "ROS 2 Jazzy jazzy: passed, scenario build-and-launch, on 2026-12-30, by rdsa-verify 1.0",
    );
  });

  it("show nothing for a part nobody tested", () => {
    const { container } = render(
      <RobotCard robot={arm()} selected={false} onSelect={() => {}} />,
    );
    expect(container.querySelector(".robot-card-compat")).toBeNull();
  });

  it("filter only by a pass", () => {
    expect(passedOn(arm(badges), "ros2-jazzy")).toBe(true);
    expect(passedOn(arm(badges), "mujoco")).toBe(false);
    expect(passedOn(arm(badges), "isaac-sim")).toBe(false);
    expect(matches(arm(badges), { verified_on: "ros2-jazzy" })).toBe(true);
    expect(matches(arm(badges), { verified_on: "mujoco" })).toBe(false);
    expect(matches(arm(), { verified_on: "ros2-jazzy" })).toBe(false);
  });

  it("list the tested profiles in a fixed order", () => {
    expect(testedProfiles([arm(), arm(badges)])).toEqual(["ros2-jazzy", "mujoco", "isaac-sim"]);
    expect(testedProfiles([arm()], ["mujoco"])).toEqual(["mujoco"]);
  });

  it("say why a stale result is stale", () => {
    expect(badgeDetail({ profile: "mujoco", label: "MuJoCo", status: "stale", version: "3",
                         reason: "geometry changed since this result" }))
      .toBe("MuJoCo 3: stale, geometry changed since this result.");
  });
});
