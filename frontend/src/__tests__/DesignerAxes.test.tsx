import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import * as THREE from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Designer } from "../Designer";
import { loadDraft } from "../designerSession";
import type { RobotDefinition } from "../robotDefinition";
import cases from "./axisCases.json";

// jsdom has no WebGL: a stage that keeps the scene.
const stages: { scene: THREE.Scene }[] = [];
vi.mock("../stage", () => ({
  createStage: () => {
    const camera = new THREE.PerspectiveCamera(35, 1, 0.01, 100);
    const stage = { scene: new THREE.Scene(), canvas: document.createElement("canvas"), camera, redraw: vi.fn(), fit: vi.fn(), showGrid: vi.fn(), dispose: vi.fn() };
    stages.push(stage);
    return stage;
  },
}));
beforeEach(() => {
  stages.length = 0;
  sessionStorage.clear();
  window.matchMedia = (() => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} })) as unknown as typeof window.matchMedia;
});
afterEach(cleanup);

const hinge = (cases as unknown as { suggestions: Record<string, { candidates: { id: string; origin: number[]; direction: number[] }[] }> }).suggestions.hinge;
const [candidate] = hinge.candidates;

/** The two parts of the hinge fixture of rdsa/test/axis_shapes.py, joined by a joint not yet placed. */
function draft(): RobotDefinition {
  return {
    schema: "rdsa.robot-definition",
    version: "1.0",
    id: "hinge",
    kind: "arm",
    root: "bracket",
    links: [{ id: "bracket" }, { id: "arm", geometry: [{ id: "arm-box", role: "visual", shape: "box", size_m: [0.1, 0.02, 0.02], origin: { translation_m: [0.05, 0, 0] } }] }],
    joints: [{ id: "elbow", type: "fixed", parent: "bracket", child: "arm", origin: { translation_m: [0, 0, 0], rpy_rad: [0, 0, 0] } }],
  };
}
const joint = () => loadDraft()!.definition.joints![0];
const lines = () => stages[0].scene.getObjectByName("axis-candidates");

async function openSuggestions(json: unknown) {
  const d = draft();
  sessionStorage.setItem("rdsa-designer", JSON.stringify({ version: 1, definition: d, baseline: JSON.stringify(d), revision: null, selection: "elbow" }));
  render(<Designer />);
  const file = new File([JSON.stringify(json)], "axes.json", { type: "application/json" });
  fireEvent.change(screen.getByLabelText("Suggestions file"), { target: { files: [file] } });
  await waitFor(() => expect(screen.getByText(/1 between bracket and arm/)).toBeInTheDocument());
}

describe("axis suggestions in the Designer (#309)", () => {
  it("lists the candidate, draws its line and shows motion at a test angle without changing the joint", async () => {
    await openSuggestions({ suggestions: hinge, preview_matrix: null });
    const card = screen.getByRole("listitem", { name: `Turning axis ${candidate.id}` });
    expect(within(card).getByText(/share one axis/)).toBeInTheDocument();
    expect(lines()?.children.length).toBe(2);
    fireEvent.click(within(card).getByRole("button", { name: /Show motion/ }));
    expect(screen.getByText(/Showing suggested axis .* at a test angle; the definition is unchanged/)).toBeInTheDocument();
    fireEvent.click(within(card).getByRole("button", { name: /Flip/ }));
    expect(within(card).getByRole("button", { name: /Flip \(−\)/ })).toBeInTheDocument();
    fireEvent.click(within(card).getByRole("button", { name: /Stop showing/ }));
    expect(screen.queryByText(/Showing suggested axis/)).toBeNull();
    expect(joint()).toEqual(draft().joints![0]);
  });

  it("accepts only with the engineer's answers, as one undoable step", async () => {
    await openSuggestions(hinge);
    const card = screen.getByRole("listitem", { name: `Turning axis ${candidate.id}` });
    fireEvent.click(within(card).getByRole("button", { name: /Accept/ }));
    expect(within(card).getByRole("alert")).toHaveTextContent(/joint_type, zero_at_reference/);
    expect(joint()).toEqual(draft().joints![0]);
    fireEvent.change(within(card).getByLabelText("Joint type"), { target: { value: "revolute" } });
    fireEvent.click(within(card).getByLabelText(/imported pose is this joint's zero/));
    fireEvent.change(within(card).getByLabelText("Lower limit"), { target: { value: "-90" } });
    fireEvent.change(within(card).getByLabelText("Upper limit"), { target: { value: "90" } });
    fireEvent.click(within(card).getByRole("button", { name: /Accept/ }));
    const placed = joint();
    expect(placed.type).toBe("revolute");
    placed.origin!.translation_m.forEach((v, i) => expect(v).toBeCloseTo(candidate.origin[i], 12));
    placed.axis!.forEach((v, i) => expect(v).toBeCloseTo(candidate.direction[i], 12));
    expect(placed.limit!.lower).toBeCloseTo(-Math.PI / 2, 12);
    expect(placed.limit!.effort).toBeUndefined();
    fireEvent.click(screen.getByRole("button", { name: /^Undo place elbow on suggested axis/ }));
    expect(joint()).toEqual(draft().joints![0]);
  });

  it("rejects a candidate, leaving no line and no change, and can show it again", async () => {
    await openSuggestions(hinge);
    fireEvent.click(screen.getByRole("button", { name: /Reject/ }));
    expect(screen.queryByRole("listitem", { name: /Turning axis/ })).toBeNull();
    expect(lines()).toBeUndefined();
    expect(screen.getByText(/1 rejected/)).toBeInTheDocument();
    expect(joint()).toEqual(draft().joints![0]);
    fireEvent.click(screen.getByRole("button", { name: "Show again" }));
    expect(screen.getByRole("listitem", { name: /Turning axis/ })).toBeInTheDocument();
  });

  it("says why there is no candidate and points to the manual path", async () => {
    const spheres = (cases as unknown as { suggestions: Record<string, unknown> }).suggestions.spheres as { bodies: Record<string, string> };
    const d = draft();
    sessionStorage.setItem("rdsa-designer", JSON.stringify({ version: 1, definition: d, baseline: JSON.stringify(d), revision: null, selection: "elbow" }));
    render(<Designer />);
    fireEvent.change(screen.getByLabelText("Suggestions file"), { target: { files: [new File([JSON.stringify(spheres)], "s.json")] } });
    await waitFor(() => expect(screen.getByText(/None between bracket and arm/)).toBeInTheDocument());
    expect(screen.getByText(/no cylindrical surface was found.*Define the joint by hand in the Designer/)).toBeInTheDocument();
  });

  it("refuses a file that is not axis suggestions", async () => {
    const d = draft();
    sessionStorage.setItem("rdsa-designer", JSON.stringify({ version: 1, definition: d, baseline: JSON.stringify(d), revision: null, selection: "elbow" }));
    render(<Designer />);
    fireEvent.change(screen.getByLabelText("Suggestions file"), { target: { files: [new File(["{}"], "x.json")] } });
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("AXIS_INPUT_INVALID"));
  });
});
