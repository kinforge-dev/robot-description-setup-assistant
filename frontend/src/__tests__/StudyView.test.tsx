import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { readStudy, witnessOf } from "../poseStudy";
import { StudyView } from "../StudyView";
import example from "../../../schemas/examples/pose-study/analytic-two-bases.json";

const study = readStudy(JSON.stringify(example.study));

describe("the pose study view", () => {
  it("compares the bases side by side", () => {
    render(<StudyView study={study} />);
    expect(screen.getByRole("columnheader", { name: "floor" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "pedestal" })).toBeInTheDocument();
    expect(screen.getAllByText("2 of 2")).toHaveLength(1);
    expect(screen.getByText("1 of 2")).toBeInTheDocument();
    // Both endpoints feasible, the approach blocked: the cycle fails.
    expect(screen.getByText("Fails")).toBeInTheDocument();
    expect(screen.getByText(/approach to pick blocked at \d+% by post/)).toBeInTheDocument();
    expect(screen.getByText(/not a deployment recommendation/i)).toBeInTheDocument();
  });

  it("shows one witness configuration", () => {
    render(<StudyView study={study} />);
    fireEvent.click(screen.getByRole("button", { name: "Inspect pick" }));
    const witness = screen.getByLabelText("Witness at pick");
    expect(witness).toHaveTextContent("seeds, no solution within limits");
    fireEvent.click(screen.getAllByRole("button", { name: /Inspect/ })[0]);
    expect(screen.getByLabelText(/Witness at/)).toHaveTextContent("Joints (deg)");
  });

  it("picks the failing sample first, else the tightest", () => {
    expect(witnessOf(study, "pedestal")?.waypoint).toBe("pick");
    expect(witnessOf(study, "floor")?.status).toBe("feasible");
  });

  it("refuses another file", () => {
    expect(() => readStudy('{"schema": "rdsa.pick-place-task"}')).toThrow("not an rdsa.pose-study");
  });
});
