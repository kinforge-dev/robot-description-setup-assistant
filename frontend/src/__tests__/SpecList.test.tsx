import { part } from "./fixtures";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { RobotConfig } from "../api";
import { SpecList } from "../SpecList";

const ur3: RobotConfig = part({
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
});

describe("SpecList", () => {
  it("renders the specifications", () => {
    render(<SpecList robot={ur3} />);
    expect(screen.getByText("Payload").nextSibling).toHaveTextContent("3 kg");
  });

  it("leaves out specifications that are not known", () => {
    const robot = {
      ...ur3,
      specifications: { ...ur3.specifications!, payload_kg: 0, collaborative: false },
    };
    render(<SpecList robot={robot} />);
    expect(screen.queryByText("Payload")).not.toBeInTheDocument();
    expect(screen.queryByText("Collaborative")).not.toBeInTheDocument();
  });

  it("shows nothing when there are no specifications", () => {
    const bare: RobotConfig = part({ id: "x", display_name: "X", category: "c" });
    const { container } = render(<SpecList robot={bare} />);
    expect(container).toBeEmptyDOMElement();
  });
});
