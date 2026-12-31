// The debugging playground in the Robot Designer page (#305), on the planar two-link sample and
// its recorded sweep (samples/planar_two_link*.json).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import * as THREE from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Designer } from "../Designer";
import { saveDraft } from "../designerSession";
import type { RobotDefinition } from "../robotDefinition";
import planar from "../samples/planar_two_link.json";
import motion from "../samples/planar_two_link.trajectory.json";

const stages: { scene: THREE.Scene }[] = [];
vi.mock("../stage", () => ({
  createStage: () => {
    const stage = {
      scene: new THREE.Scene(),
      canvas: document.createElement("canvas"),
      camera: new THREE.PerspectiveCamera(),
      redraw: vi.fn(),
      fit: vi.fn(),
      showGrid: vi.fn(),
      dispose: vi.fn(),
    };
    stages.push(stage);
    return stage;
  },
}));

const definition = planar as unknown as RobotDefinition;
beforeEach(() => {
  stages.length = 0;
  sessionStorage.clear();
  window.matchMedia = (() => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} })) as unknown as typeof window.matchMedia;
  saveDraft({ definition, baseline: JSON.stringify(definition), revision: null, selection: "@component" });
  render(<Designer />);
  fireEvent.click(screen.getByRole("button", { name: /Playground/ }));
});
afterEach(cleanup);

const playground = () => within(screen.getByRole("region", { name: "Playground" }));
const scene = () => stages[stages.length - 1].scene;
const named = (name: string) => {
  const found: THREE.Object3D[] = [];
  scene().traverse((o) => o.name === name && found.push(o));
  return found;
};
const cell = (row: string) => playground().getByRole("rowheader", { name: row }).nextElementSibling!.textContent;
const findings = async () => {
  await waitFor(() => expect(playground().getByText(/checked samples/)).toBeInTheDocument());
  return playground().getAllByRole("listitem").filter((li) => li.textContent?.startsWith("Sample "));
};
const open = (text: string, name = "motion.json") => {
  const input = screen.getByRole("region", { name: "Playground" }).querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File([text], name, { type: "application/json" })] } });
};

describe("Debugging playground", () => {
  it("points a reversed axis and a limit excursion to their exact samples, and selects the joint", async () => {
    fireEvent.click(playground().getByRole("button", { name: /Sample motion/ }));
    const items = await findings();
    expect(items.map((li) => li.textContent?.match(/^Sample \d+ \S+/)?.[0])).toEqual([
      "Sample 0 TRAJECTORY_NEAR_SINGULAR",
      "Sample 51 TRAJECTORY_TCP_MISMATCH",
      "Sample 79 TRAJECTORY_LIMIT",
      "Sample 200 TRAJECTORY_NEAR_SINGULAR",
    ]);
    fireEvent.click(within(items[1]).getByRole("button", { name: "Sample 51" }));
    expect(playground().getByText(/1\.020 s · sample 51 of 201/)).toBeInTheDocument();
    // The offending joint is selected in the tree, the inspector and the 3D view.
    expect(document.querySelector<HTMLElement>('[role="treeitem"][aria-selected="true"]')?.dataset.id).toBe("j2");
    expect(cell("Recorded")).toMatch(/off by/);
    fireEvent.click(within(items[2]).getByRole("button", { name: "Sample 79" }));
    expect(playground().getByText(/sample 79 of 201/)).toBeInTheDocument();
  });

  it("shows a rank drop stretched out and a well-conditioned bent pose", async () => {
    fireEvent.click(playground().getByRole("button", { name: /Sample motion/ }));
    await findings();
    expect(cell("σmin / σmax")).toMatch(/^0 near singular · rank 1 of 2/);
    fireEvent.change(playground().getByRole("slider", { name: "Time" }), { target: { value: "2.5" } });
    expect(cell("σmin / σmax")).not.toMatch(/near singular/);
    expect(cell("σmin / σmax")).toMatch(/rank 2 of 2/);
  });

  it("reproduces the same frame values when scrubbed back", async () => {
    fireEvent.click(playground().getByRole("button", { name: /Sample motion/ }));
    await findings();
    const slider = playground().getByRole("slider", { name: "Time" });
    fireEvent.change(slider, { target: { value: "1.7" } });
    const first = [cell("Shoulder"), cell("Elbow"), cell("Tool point")];
    fireEvent.change(slider, { target: { value: "3.9" } });
    expect(cell("Tool point")).not.toEqual(first[2]);
    fireEvent.change(slider, { target: { value: "1.7" } });
    expect([cell("Shoulder"), cell("Elbow"), cell("Tool point")]).toEqual(first);
    // Step and bookmarks land on the same sample values.
    fireEvent.click(playground().getByRole("button", { name: "Bookmark" }));
    fireEvent.click(playground().getByRole("button", { name: "Next sample" }));
    fireEvent.click(playground().getByRole("button", { name: /^1\.700 s/ }));
    expect([cell("Shoulder"), cell("Elbow"), cell("Tool point")]).toEqual(first);
  });

  it("draws the trail and moves the robot, without changing the definition", async () => {
    fireEvent.click(playground().getByRole("button", { name: /Sample motion/ }));
    await findings();
    await waitFor(() => expect(named("trail")).toHaveLength(1));
    expect(named("recorded")).toHaveLength(1);
    expect(named("trail-cursor")).toHaveLength(1);
    expect(screen.getByText(/Only this drawing moves; nothing is sent to a robot/)).toBeInTheDocument();
    expect(screen.getByText("Saved")).toBeInTheDocument();
  });

  it("shows that there is no collision backend", async () => {
    fireEvent.click(playground().getByRole("button", { name: /Sample motion/ }));
    await findings();
    expect(playground().getByText(/this page has no collision backend/)).toBeInTheDocument();
    expect(playground().getAllByText("NOT_RUN").length).toBeGreaterThan(0);
  });

  it("refuses a malformed timestamp and an unknown joint, naming the sample", async () => {
    const f = JSON.parse(JSON.stringify(motion));
    f.points[7].t = f.points[6].t;
    f.joint_names = ["j1", "elbow"];
    open(JSON.stringify(f), "broken.json");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("broken.json is not loaded");
    expect(alert).toHaveTextContent(/TRAJECTORY_UNKNOWN_JOINT Column 2: "elbow" is not a joint/);
    expect(alert).toHaveTextContent(/TRAJECTORY_TIMESTAMP Sample 7: t = 0\.12 is not later/);
  });

  it("keeps the result of the newest settings when an older check is cancelled", async () => {
    fireEvent.click(playground().getByRole("button", { name: /Sample motion/ }));
    // Change the task rows while the first check is still running: all six rows with two
    // joints are never full rank, so only the newer check finds one singular run over all.
    fireEvent.change(playground().getByRole("combobox", { name: "Task rows" }), { target: { value: "3" } });
    const items = await findings();
    await act(() => new Promise((r) => setTimeout(r, 50)));
    const singular = items.filter((li) => li.textContent?.includes("NEAR_SINGULAR"));
    expect(singular).toHaveLength(1);
    expect(singular[0].textContent).toMatch(/from sample 0 to 200/);
  });
});
