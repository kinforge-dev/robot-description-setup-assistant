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

describe("the joints in numbers (#219)", () => {
  const props = {
    ranges: { shoulder: { min: -Math.PI, max: Math.PI / 2, linear: false }, lift: { min: 0, max: 0.4, linear: true } },
    pose: { shoulder: 0, lift: 0.1 },
    live: null,
    onHome: vi.fn(),
    onRandomize: vi.fn(),
  };

  it("shows the limits of each joint", () => {
    render(<JointControls {...props} onChange={vi.fn()} />);
    expect(screen.getByText("-180° … 90°")).toBeInTheDocument();
    expect(screen.getByText("0 mm … 400 mm")).toBeInTheDocument();
  });

  it("takes a typed value, in degrees or mm, within the limits", () => {
    const onChange = vi.fn();
    render(<JointControls {...props} onChange={onChange} />);
    const shoulder = screen.getByRole("spinbutton", { name: "shoulder in degrees" });
    expect(shoulder).toHaveValue(0);
    fireEvent.change(shoulder, { target: { value: "45" } });
    expect(onChange).toHaveBeenLastCalledWith("shoulder", Math.PI / 4);
    fireEvent.change(shoulder, { target: { value: "120" } }); // beyond the limit
    expect(onChange).toHaveBeenLastCalledWith("shoulder", Math.PI / 2);
    const lift = screen.getByRole("spinbutton", { name: "lift in mm" });
    expect(lift).toHaveValue(100);
    fireEvent.change(lift, { target: { value: "250" } });
    expect(onChange).toHaveBeenLastCalledWith("lift", 0.25);
    onChange.mockClear();
    fireEvent.change(lift, { target: { value: "" } }); // while the user types
    expect(onChange).not.toHaveBeenCalled();
  });

  it("copies the pose as YAML for joint_state_publisher", async () => {
    const writeText = vi.fn(async () => {});
    Object.assign(navigator, { clipboard: { writeText } });
    render(<JointControls {...props} onChange={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /copy pose/i }));
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining('"shoulder": 0\n"lift": 0.1\n'));
    expect(await screen.findByText(/copied/i)).toBeInTheDocument();
  });
});
