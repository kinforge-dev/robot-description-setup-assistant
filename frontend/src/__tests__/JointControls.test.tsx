import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { JointControls } from "../JointControls";
import { DEFAULT_SOURCE, failed, liveStatus, type LiveState } from "../liveJoints";
import type { Match } from "../liveRobot";
import { randomPoseNote } from "../pose";

const range = { min: -1, max: 1, linear: false };

const same = { same: true, text: "it matches" };

function show(live: LiveState | null, match: Match | null = same, onAnyway = vi.fn()) {
  render(
    <JointControls
      ranges={{ a: range, b: range }}
      pose={{ a: 0, b: 0 }}
      live={live && liveStatus(live, ["a", "b"], DEFAULT_SOURCE, match)}
      onChange={vi.fn()}
      onHome={vi.fn()}
      onRandomize={vi.fn()}
      onAnyway={onAnyway}
    />,
  );
  const [a, b] = screen.getAllByRole("slider");
  return { a, b, home: screen.queryByRole("button", { name: "Home" }) };
}

const note = () => document.querySelector(".live-note");

describe("JointControls", () => {
  it("is moved by the user without the live switch", () => {
    const { a, b, home } = show(null);
    expect(a).toBeEnabled();
    expect(b).toBeEnabled();
    expect(home).toBeInTheDocument();
    expect(note()).toBeNull();
  });

  it("says what a random pose is worth", () => {
    render(
      <JointControls
        ranges={{ a: range }}
        pose={{ a: 0 }}
        live={null}
        note={randomPoseNote(2)}
        onChange={vi.fn()}
        onHome={vi.fn()}
        onRandomize={vi.fn()}
      />,
    );
    expect(screen.getByText(/may overlap/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Randomize pose" })).toBeInTheDocument();
  });

  it("is moved by ROS when it sends every joint", () => {
    const { a, b, home } = show({ joints: { a: 0, b: 0 }, ages: { a: 0, b: 0 } });
    expect(a).toBeDisabled();
    expect(b).toBeDisabled();
    expect(home).toBeNull();
    expect(note()).toHaveClass("live");
  });

  it("is not called live while nobody knows the robot", () => {
    const { a } = show({ joints: { a: 0, b: 0 }, ages: { a: 0, b: 0 } }, null);
    expect(a).toBeDisabled();
    expect(note()).toHaveClass("unverified");
    expect(screen.getByText(/not verified/)).toBeInTheDocument();
  });

  it("does not follow another robot unless the user wants it", () => {
    const anyway = vi.fn();
    const other = { same: false, text: "it is another" };
    const { a } = show({ joints: { a: 0, b: 0 }, ages: { a: 0, b: 0 } }, other, anyway);
    expect(a).toBeEnabled();
    expect(note()).toHaveClass("mismatch");
    expect(screen.getByText("it is another")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Move it anyway" }));
    expect(anyway).toHaveBeenCalledOnce();
  });

  it("leaves the joints that ROS does not move to the user", () => {
    const { a, b, home } = show({ joints: { a: 0 }, ages: { a: 0 } });
    expect(a).toBeDisabled();
    expect(b).toBeEnabled();
    expect(home).toBeNull();
    expect(note()).toHaveTextContent("only 1 of 2 joints");
  });

  it.each([
    ["an error", failed("no rclpy"), "error"],
    ["no message yet", { joints: {}, ages: {} }, "waiting"],
    ["another robot", { joints: { x: 0 }, ages: { x: 0 } }, "waiting"],
    ["old values", { joints: { a: 0, b: 0 }, ages: { a: 9, b: 9 } }, "stale"],
  ])("goes back to the user with %s", (_, live, kind) => {
    const { a, home } = show(live);
    expect(a).toBeEnabled();
    expect(home).toBeInTheDocument();
    expect(note()).toHaveClass(kind);
    expect(note()).not.toHaveClass("live");
  });
});
