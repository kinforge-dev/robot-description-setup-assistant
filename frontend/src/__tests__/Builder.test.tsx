import { part } from "./fixtures";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchUrdf, filterRobots, type RobotConfig } from "../api";
import { Builder, type AssemblyParts } from "../Builder";
import { forgetCatalog } from "../catalogStore";
import type { MeshPart } from "../custom";
import { deletePart } from "../customStore";

vi.mock("../api", async (orig) => {
  const actual = await orig<typeof import("../api")>();
  return {
    ...actual,
    filterRobots: vi.fn(),
    fetchUrdf: vi.fn(),
  };
});

const hand: MeshPart = {
  id: "custom_hand_0001",
  type: "end_effector",
  name: "My hand",
  files: [],
  mesh: "hand.stl",
  scale: 0.001,
  meshXyz: [0, 0, 0],
  meshRpy: [0, 0, 0],
  mountXyz: [0, 0, 0.1],
  mountRpy: [0, 0, 0],
  mass: 1,
  size: [0.1, 0.1, 0.1],
  center: [0, 0, 0.05],
};

vi.mock("../customStore", () => ({
  customParts: async () => new Map([[hand.id, hand]]),
  addPart: vi.fn(),
  deletePart: vi.fn(),
  storageProblem: () => null,
}));

// Viewer3D pulls in three.js/WebGL which jsdom cannot run; stub it.
vi.mock("../Viewer3D", () => ({
  Viewer3D: ({ urdfXml, children }: { urdfXml: string; children?: ReactNode }) => (
    <div data-testid="viewer">
      {urdfXml.length} chars {children}
    </div>
  ),
}));

const arms: RobotConfig[] = [
  part({ id: "ur3", display_name: "UR3", category: "universal_robots", type: "arm" }),
  part({ id: "ur5", display_name: "UR5", category: "universal_robots", type: "arm" }),
  part({
    id: "crx10ia",
    display_name: "CRX-10iA",
    category: "fanuc",
    type: "arm",
    description: "FANUC collaborative arm, für Werkbänke",
  }),
];
const ees: RobotConfig[] = [
  part({
    id: "robotiq_2f85",
    display_name: "Robotiq 2F-85",
    category: "grippers",
    type: "end_effector",
  }),
];
const bases: RobotConfig[] = [
  part({
    id: "pedestal_large",
    display_name: "Pedestal (Large)",
    category: "bases",
    type: "base",
  }),
];

beforeEach(() => {
  forgetCatalog(); // each test has a catalog of its own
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

describe("the lists of parts (#211)", () => {
  it("are asked for once, not again when the Builder comes back", async () => {
    const { unmount } = render(<Page />);
    expect(await screen.findByText("UR3")).toBeInTheDocument();
    unmount();
    render(<Page />);
    expect(await screen.findByText("UR3")).toBeInTheDocument();
    expect(vi.mocked(filterRobots).mock.calls.map(([f]) => f.type).sort()).toEqual([
      "arm",
      "base",
      "end_effector",
    ]);
  });

  it("can be loaded again after a failure", async () => {
    vi.mocked(filterRobots).mockRejectedValueOnce(new Error("503"));
    render(<Page />);
    expect(await screen.findByRole("alert")).toHaveTextContent("503");
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText("UR3")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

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

  it("finds a part as the Catalog does: by its id, its description, any letter (#184)", async () => {
    render(<Page />);
    await screen.findByText("UR3");
    const search = screen.getByRole("searchbox", { name: /search parts/i });
    for (const words of ["crx10ia", "collaborative", "für"]) {
      fireEvent.change(search, { target: { value: words } });
      expect(screen.getByText("CRX-10iA")).toBeInTheDocument();
      expect(screen.queryByText("UR3")).not.toBeInTheDocument();
    }
  });

  it("brings the model into sight after a pick on a phone (#192)", async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    const narrow = (matches: boolean) =>
      vi.stubGlobal("matchMedia", (query: string) => ({ matches, media: query }));
    narrow(false);
    render(<Page />);
    fireEvent.click(await screen.findByText("UR3"));
    expect(scroll).not.toHaveBeenCalled(); // beside the list, in sight already
    narrow(true);
    fireEvent.click(screen.getByText("UR5"));
    expect(scroll).toHaveBeenCalledOnce();
    expect(scroll.mock.contexts[0]).toHaveClass("builder-view");
    vi.unstubAllGlobals();
  });

  it("chooses a brand and sorts by payload, as the Catalog does (#222)", async () => {
    const big = part({
      id: "ur10",
      display_name: "UR10",
      category: "universal_robots",
      specifications: { payload_kg: 10 } as never,
    });
    vi.mocked(filterRobots).mockImplementation(async (f) =>
      f?.type === "arm" ? [...arms, big] : [],
    );
    render(<Page />);
    await screen.findByText("UR10");
    fireEvent.change(screen.getByLabelText("Brand"), { target: { value: "universal_robots" } });
    expect(screen.queryByText("CRX-10iA")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Sort by"), { target: { value: "payload" } });
    const names = screen.getAllByRole("button", { name: /^UR/ }).map((b) => b.textContent);
    expect(names[0]).toMatch(/^UR10/);
  });

  it("moves a part off the flange, and the model and the package get it (#218)", async () => {
    render(<Page start={{ arm: arms[0] }} />);
    fireEvent.click(await screen.findByText("Robotiq 2F-85"));
    fireEvent.click(screen.getByRole("button", { name: /Offset of Robotiq 2F-85/ }));
    fireEvent.change(screen.getByLabelText("z of Robotiq 2F-85 in mm"), { target: { value: "25" } });
    fireEvent.change(screen.getByLabelText("Roll of Robotiq 2F-85 in degrees"), {
      target: { value: "90" },
    });
    await waitFor(() =>
      expect(fetchUrdf).toHaveBeenLastCalledWith(
        { arm: "ur3", end_effector: "robotiq_2f85", base: undefined },
        expect.anything(),
        {},
        { end_effector: [0, 0, 25, 90, 0] },
      ),
    );
    expect(screen.getByRole("link", { name: /download ros 2 package/i }).getAttribute("href")).toContain(
      "end_effector_offset=0%2C0%2C25%2C90%2C0",
    );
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

  it("offers the user's own parts, and joins them with the catalog in the browser", async () => {
    vi.mocked(fetchUrdf).mockResolvedValue({
      urdf_xml:
        '<robot name="ur3"><link name="world"/><joint name="m" type="fixed"><parent link="world"/><child link="tool0"/></joint><link name="tool0"/></robot>',
      mesh_base: "/meshes",
    });
    render(<Page start={{ arm: arms[0] }} />);
    fireEvent.click(screen.getByRole("tab", { name: /end-effector/i }));
    fireEvent.click(await screen.findByText("My hand"));
    await waitFor(() => expect(fetchUrdf).toHaveBeenLastCalledWith({ arm: "ur3" }));
    expect(await screen.findByTestId("viewer")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /add your own gripper/i }));
    expect(await screen.findByRole("form", { name: /add your own gripper/i })).toBeInTheDocument();
    expect(screen.getByLabelText(/mesh file/i)).toHaveAttribute("accept", ".stl,.dae,.obj");
  });

  it("keeps a part that the browser could not remove, and says so", async () => {
    vi.mocked(deletePart).mockRejectedValueOnce(new Error("QuotaExceededError"));
    render(<Page />);
    fireEvent.click(screen.getByRole("tab", { name: /end-effector/i }));
    fireEvent.click(await screen.findByRole("button", { name: "Remove My hand" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /My hand could not be removed from this browser, so it would come back/,
    );
    expect(screen.getByText("My hand")).toBeInTheDocument();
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

  describe("a gripper that is too heavy for the arm", () => {
    const specs = (payload_kg: number, weight_kg: number) => ({
      degrees_of_freedom: 6,
      payload_kg,
      reach_mm: 0,
      weight_kg,
      repeatability_mm: 0,
      collaborative: false,
    });
    const small = { ...arms[0], id: "small", display_name: "Small", specifications: specs(0.5, 7) };
    const big = { ...arms[1], id: "big", display_name: "Big", specifications: specs(5, 30) };
    const unknown = { ...arms[1], id: "old", display_name: "Old", specifications: specs(0, 0) };
    const gripper = { ...ees[0], specifications: specs(5, 0.9) };
    const table = { ...bases[0], specifications: specs(0, 80) };

    beforeEach(() => {
      vi.mocked(filterRobots).mockImplementation(async (f) =>
        f?.type === "arm" ? [small, big, unknown] : f?.type === "base" ? [table] : [gripper],
      );
    });
    const pick = async (tab: RegExp, name: string) => {
      fireEvent.click(screen.getByRole("tab", { name: tab }));
      fireEvent.click(await screen.findByRole("button", { name: new RegExp(`^${name}`) }));
    };
    const advice = () => document.querySelector(".payload-advice");

    it("gets a warning at once, and the model stays", async () => {
      render(<Page start={{ arm: small }} />);
      expect(advice()).toBeNull();
      await pick(/^End-effector/, "Robotiq");
      expect(advice()).toHaveTextContent(/0\.9 kg exceeds .* 0\.5 kg by 0\.4 kg/);
      expect(await screen.findByTestId("viewer")).toBeInTheDocument();
      expect(await screen.findByRole("link", { name: /download/i })).toBeInTheDocument();
      expect(screen.queryByRole("alert")).toBeNull(); // the model is valid

      await pick(/^Arm/, "Big");
      expect(advice()).toBeNull();
      await pick(/^Arm/, "Old");
      expect(advice()).toHaveTextContent(/not known/);
      await pick(/^Arm/, "Small");
      expect(advice()).toHaveTextContent(/exceeds/);
      await pick(/^End-effector/, "Robotiq"); // off again
      expect(advice()).toBeNull();
    });

    it("does not count the base", async () => {
      render(<Page start={{ arm: small }} />);
      await pick(/^Base/, "Pedestal");
      expect(advice()).toBeNull();
    });
  });
});
