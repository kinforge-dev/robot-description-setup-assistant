import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchUrdf, filterRobots, type RobotConfig } from "../api";
import { Builder, type AssemblyParts } from "../Builder";

vi.mock("../api", async (orig) => {
  const actual = await orig<typeof import("../api")>();
  return {
    ...actual,
    filterRobots: vi.fn(),
    fetchUrdf: vi.fn(),
  };
});

// Viewer3D pulls in three.js/WebGL which jsdom cannot run; stub it.
vi.mock("../Viewer3D", () => ({
  Viewer3D: ({ urdfXml, children }: { urdfXml: string; children?: ReactNode }) => (
    <div data-testid="viewer">
      {urdfXml.length} chars {children}
    </div>
  ),
}));

const arms: RobotConfig[] = [
  { id: "ur3", display_name: "UR3", category: "universal_robots", type: "arm" },
  { id: "ur5", display_name: "UR5", category: "universal_robots", type: "arm" },
];
const ees: RobotConfig[] = [
  {
    id: "robotiq_2f85",
    display_name: "Robotiq 2F-85",
    category: "grippers",
    type: "end_effector",
  },
];
const bases: RobotConfig[] = [
  {
    id: "pedestal_large",
    display_name: "Pedestal (Large)",
    category: "bases",
    type: "base",
  },
];

beforeEach(() => {
  vi.mocked(filterRobots).mockImplementation(async (f) => {
    if (f?.type === "arm") return arms;
    if (f?.type === "end_effector") return ees;
    if (f?.type === "base") return bases;
    return [];
  });
  vi.mocked(fetchUrdf).mockResolvedValue({
    urdf_xml: "<robot/>",
    mesh_base: "/meshes/",
  });
});

/** The parts are kept by the page around it. */
function Page({ start = {} }: { start?: AssemblyParts }) {
  const [parts, setParts] = useState(start);
  return <Builder parts={parts} onChange={setParts} />;
}

describe("Builder", () => {
  it("shows arm cards on the active tab and an empty preview", async () => {
    render(<Page />);
    expect(await screen.findByText("UR3")).toBeInTheDocument();
    expect(screen.getByText("UR5")).toBeInTheDocument();
    expect(
      screen.getByText(/select an arm to start building/i),
    ).toBeInTheDocument();
  });

  it("renders the live preview after picking an arm", async () => {
    render(<Page />);
    fireEvent.click(await screen.findByText("UR3"));
    expect(await screen.findByTestId("viewer")).toBeInTheDocument();
    expect(fetchUrdf).toHaveBeenCalledWith({ arm: "ur3" });
  });

  it("finds a part by its name or brand", async () => {
    render(<Page />);
    await screen.findByText("UR3");
    const search = screen.getByRole("searchbox", { name: /search parts/i });
    fireEvent.change(search, { target: { value: "universal 5" } });
    expect(screen.getByText("UR5")).toBeInTheDocument();
    expect(screen.queryByText("UR3")).not.toBeInTheDocument();
  });

  it("shows and offers the whole assembly as one model", async () => {
    render(<Page start={{ arm: arms[0] }} />);
    fireEvent.click(await screen.findByText("Robotiq 2F-85"));
    fireEvent.click(screen.getByRole("tab", { name: /base/i }));
    fireEvent.click(await screen.findByText("Pedestal (Large)"));
    const ids = { arm: "ur3", end_effector: "robotiq_2f85", base: "pedestal_large" };
    await waitFor(() => expect(fetchUrdf).toHaveBeenLastCalledWith(ids));
    expect(screen.getByRole("link", { name: /download/i })).toHaveAttribute(
      "href",
      "/api/assembly/package?arm=ur3&end_effector=robotiq_2f85&base=pedestal_large",
    );
  });

  it("says that a model could not be loaded and stays usable", async () => {
    vi.mocked(fetchUrdf).mockRejectedValue(new Error("500"));
    render(<Page />);
    fireEvent.click(await screen.findByText("UR3"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load");
    expect(screen.getByText("UR5")).toBeInTheDocument();
  });

  it("switches tabs to show end-effector cards (no None card)", async () => {
    render(<Page />);
    await screen.findByText("UR3");
    fireEvent.click(screen.getByRole("tab", { name: /end-effector/i }));
    expect(await screen.findByText("Robotiq 2F-85")).toBeInTheDocument();
    // No standalone "None" card — clearing is done by toggling the card off.
    expect(
      screen.queryByRole("button", { name: "None" }),
    ).not.toBeInTheDocument();
    // Arm cards are hidden on this tab.
    expect(screen.queryByText("UR3")).not.toBeInTheDocument();
  });

  it("toggles a card off when clicked twice (select then unselect)", async () => {
    render(<Page />);
    const ur5Card = await screen.findByRole("button", { name: "UR5" });
    // Select → tab pick reflects UR5, preview appears.
    fireEvent.click(ur5Card);
    expect(
      await screen.findByRole("tab", { name: "Arm UR5" }),
    ).toBeInTheDocument();
    expect(await screen.findByTestId("viewer")).toBeInTheDocument();

    // Click the same card again → cleared back to "Required", preview empty.
    fireEvent.click(screen.getByRole("button", { name: "UR5" }));
    expect(
      await screen.findByRole("tab", { name: "Arm Required" }),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("viewer")).not.toBeInTheDocument();
  });

  it("clears the whole assembly with the Clear button", async () => {
    render(<Page />);
    const clear = await screen.findByRole("button", { name: /clear assembly/i });
    expect(clear).toBeDisabled();

    fireEvent.click(await screen.findByRole("button", { name: "UR5" }));
    await screen.findByTestId("viewer");
    await waitFor(() => expect(clear).not.toBeDisabled());

    fireEvent.click(clear);
    expect(
      await screen.findByRole("tab", { name: "Arm Required" }),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("viewer")).not.toBeInTheDocument();
    expect(clear).toBeDisabled();
  });
});
