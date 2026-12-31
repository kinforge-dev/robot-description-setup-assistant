import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchUrdf, filterRobots, type RobotConfig } from "../api";
import { STORAGE_KEY } from "../workcellModel";
import { Workcell } from "../Workcell";
import cases from "./sceneCases.json";

vi.mock("../api", async (orig) => ({
  ...(await orig<typeof import("../api")>()),
  fetchUrdf: vi.fn(),
  filterRobots: vi.fn(),
}));
vi.mock("../Viewer3D", () => ({
  Viewer3D: ({ urdfXml }: { urdfXml: string }) => (
    <div data-testid="viewer">
      {[...urdfXml.matchAll(/<link name="([^"]+)"/g)].map((m) => m[1]).join(" ")}
    </div>
  ),
}));

const arm = { id: "demo_arm", display_name: "Demo arm", type: "arm" } as RobotConfig;

beforeEach(() => {
  localStorage.clear();
  vi.mocked(filterRobots).mockImplementation(async (f) => (f.type === "arm" ? [arm] : []));
  vi.mocked(fetchUrdf).mockResolvedValue({ urdf_xml: cases.arm, mesh_base: "/meshes" });
});

const field = (name: string) => screen.getByRole("textbox", { name });

describe("the workcell designer", () => {
  it("lays out two stations with one arm each, shared meshes, prefixed joints", async () => {
    render(<Workcell />);
    await waitFor(() => expect(screen.getByRole("option", { name: "Demo arm" })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Load example" }));
    const viewer = await screen.findByTestId("viewer");
    await waitFor(() => expect(viewer).toHaveTextContent("station_b_tool0"));
    expect(viewer).toHaveTextContent("station_a_tool0");
    // One request for the arm's URDF: both instances share it, and its meshes.
    expect(vi.mocked(fetchUrdf)).toHaveBeenCalledTimes(1);
    const tree = screen.getByRole("tree", { name: "TF tree" });
    expect(within(tree).getAllByRole("treeitem").length).toBe(16);
    const targets = screen.getByRole("region", { name: "Export targets" });
    expect(within(targets).getByText("Whole cell")).toBeInTheDocument();
    expect(within(targets).getByText("Not supported")).toBeInTheDocument();
    expect(within(targets).getAllByText(/belt motion of station_a_conveyor, station_b_conveyor/).length).toBeGreaterThan(0);
  });

  it("moves a station's conveyor with the keyboard, undoes it, and keeps it in the browser", async () => {
    render(<Workcell />);
    await waitFor(() => expect(screen.getByRole("option", { name: "Demo arm" })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Load example" }));
    fireEvent.click(screen.getByRole("button", { name: /Fixturestation_b_conveyor/ }));
    expect(field("x (mm)")).toHaveValue("0");
    fireEvent.click(screen.getByRole("button", { name: "Move x by +10 mm" }));
    expect(field("x (mm)")).toHaveValue("10");
    fireEvent.change(field("y (mm)"), { target: { value: "12 inch" } });
    fireEvent.blur(field("y (mm)"));
    expect(screen.getByRole("alert")).toHaveTextContent("a number in mm");
    expect(field("y (mm)")).toHaveAttribute("aria-invalid", "true");
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)!);
    const conveyor = saved.entities.find((e: { id: string }) => e.id === "station_b_conveyor");
    expect(conveyor.transform.translation_m).toEqual([0.01, -0.9, 0]);
    fireEvent.click(screen.getByRole("button", { name: /Undo/ }));
    expect(field("x (mm)")).toHaveValue("0");
  });

  it("offers no parent that would make a loop, and blocks one in a file with the entity marked", async () => {
    render(<Workcell />);
    await waitFor(() => expect(screen.getByRole("option", { name: "Demo arm" })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Load example" }));
    fireEvent.click(screen.getByRole("button", { name: /^Stationstation_a$/ }));
    const parents = within(screen.getByRole("combobox", { name: "Parent" })).getAllByRole("option");
    expect(parents.map((o) => o.textContent)).not.toContain("station_a_pallet");
    expect(parents.map((o) => o.textContent)).toContain("station_b_pallet");

    const looped = structuredClone(cases.cases[0].scene) as { entities: { id: string; parent: unknown }[] };
    looped.entities.find((e) => e.id === "table")!.parent = { entity: "camera", frame: "origin" };
    await act(async () => {
      fireEvent.change(screen.getByLabelText("Scene file"), {
        target: { files: [new File([JSON.stringify(looped)], "looped.scene.json")] },
      });
    });
    expect(await screen.findByText(/The scene has problems/)).toBeInTheDocument();
    const problems = screen.getByRole("region", { name: "Problems" });
    expect(within(problems).getByText("SCENE_CYCLE")).toBeInTheDocument();
    const lost = screen.getByRole("list", { name: "Not attached" });
    const marked = within(lost).getAllByRole("button").filter((b) => b.getAttribute("aria-invalid") === "true");
    expect(marked.map((b) => b.textContent)).toEqual(expect.arrayContaining([expect.stringContaining("table")]));
    fireEvent.click(within(problems).getByRole("button", { name: /Show/ }));
    expect(screen.getByRole("complementary", { name: "Inspector" })).toHaveTextContent("the parents form a loop");
    fireEvent.click(screen.getByRole("button", { name: /Undo/ }));
    expect(screen.queryByRole("region", { name: "Problems" })).toBeNull();
  });

  it("opens a saved scene and refuses another file", async () => {
    render(<Workcell />);
    const input = screen.getByLabelText("Scene file") as HTMLInputElement;
    const scene = cases.cases[0].scene;
    await act(async () => {
      fireEvent.change(input, { target: { files: [new File([JSON.stringify(scene)], "cell.scene.json")] } });
    });
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Opened cell.scene.json."));
    expect(screen.getByRole("button", { name: /Fixturetable/ })).toBeInTheDocument();
    await act(async () => {
      fireEvent.change(input, { target: { files: [new File(["{}"], "other.json")] } });
    });
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("other.json was not opened"));
  });
});
