import { part } from "./fixtures";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { RobotConfig } from "../api";
import { RobotGrid } from "../RobotGrid";

const robots: RobotConfig[] = [
  part({
    id: "ur3",
    display_name: "UR3",
    category: "universal_robots",
    specifications: {
      degrees_of_freedom: 6,
      payload_kg: 3,
      reach_mm: 500,
      weight_kg: 11,
      repeatability_mm: 0.1,
      collaborative: true,
    },
  }),
  part({ id: "ur5", display_name: "UR5", category: "universal_robots" }),
];

describe("RobotGrid", () => {
  it("renders a card per robot and the count", () => {
    render(
      <RobotGrid
        robots={robots}
        selectedId={null}
        onSelect={vi.fn()}
        total={2}
        onLoadMore={vi.fn()}
      />,
    );
    expect(screen.getByText("UR3")).toBeInTheDocument();
    expect(screen.getByText("UR5")).toBeInTheDocument();
    expect(screen.getByText("2 results")).toBeInTheDocument();
  });

  it("calls onSelect with the robot id when a card is clicked", () => {
    const onSelect = vi.fn();
    render(
      <RobotGrid
        robots={robots}
        selectedId={null}
        onSelect={onSelect}
        total={2}
        onLoadMore={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByText("UR3"));
    expect(onSelect).toHaveBeenCalledWith("ur3");
  });

  it("renders an empty state when there are no robots", () => {
    render(
      <RobotGrid
        robots={[]}
        selectedId={null}
        onSelect={vi.fn()}
        total={0}
        onLoadMore={vi.fn()}
      />,
    );
    expect(screen.getByText("0 results")).toBeInTheDocument();
    expect(screen.getByText(/No robots match/i)).toBeInTheDocument();
  });

  it("shows Load more when more robots exist and fires the callback", () => {
    const onLoadMore = vi.fn();
    render(
      <RobotGrid
        robots={robots}
        selectedId={null}
        onSelect={vi.fn()}
        total={50}
        onLoadMore={onLoadMore}
      />,
    );
    expect(screen.getByText("Showing 2 of 50")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Load more"));
    expect(onLoadMore).toHaveBeenCalled();
  });

  it("finds its columns also when it was empty first", () => {
    const width = vi
      .spyOn(HTMLElement.prototype, "clientWidth", "get")
      .mockReturnValue(1100);
    try {
      const props = { selectedId: null, onSelect: vi.fn(), onLoadMore: vi.fn() };
      const { container, rerender } = render(<RobotGrid robots={[]} total={0} {...props} />);
      rerender(<RobotGrid robots={robots} total={2} {...props} />);
      const row = container.querySelector<HTMLElement>(".robot-row")!;
      expect(row.style.gridTemplateColumns).toBe("repeat(5, minmax(0, 1fr))");
    } finally {
      width.mockRestore();
    }
  });
});
