// Physical properties and gripper behaviour in the Robot Designer page (#303). The gripper is
// samples/jaws_85.json: the jaws_85 case of gripperCases.json with geometry, mass and inertia.
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import * as THREE from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Designer } from "../Designer";
import { loadDraft, saveDraft } from "../designerSession";
import type { RobotDefinition } from "../robotDefinition";
import demo from "../samples/jaws_85.json";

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

const definition = demo as unknown as RobotDefinition;
beforeEach(() => {
  stages.length = 0;
  sessionStorage.clear();
  window.matchMedia = (() => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} })) as unknown as typeof window.matchMedia;
  saveDraft({ definition, baseline: JSON.stringify(definition), revision: null, selection: "@component" });
  render(<Designer />);
});
afterEach(cleanup);

const scene = () => stages[stages.length - 1].scene;
const drawn = (test: (o: THREE.Object3D) => boolean) => {
  const found: THREE.Object3D[] = [];
  scene().traverse((o) => test(o) && found.push(o));
  return found;
};
const toggle = (name: string) => fireEvent.click(within(screen.getByRole("toolbar", { name: "View" })).getByRole("button", { name }));
/** Where an object is in the component's own frame (the scene root turns Z up to the screen). */
const local = (o: THREE.Object3D) => {
  const root = scene().children.find((c) => c.userData.root || c.type === "Group")!;
  return root.worldToLocal(o.getWorldPosition(new THREE.Vector3()));
};
const jawY = (link: string) => local(drawn((o) => o.userData.entity === link && o.userData.geometry === true && !o.userData.collision)[0]).y;

describe("Physical properties and gripper behaviour", () => {
  it("draws collision apart from visuals, and shows collision with visuals off", () => {
    const collision = () => drawn((o) => o.userData.collision === true);
    // The finger contact boxes are collision only; the palm is both; the pad mesh is not loaded.
    expect(collision().map((o) => o.userData.entity).sort()).toEqual(["finger_left", "finger_right"]);
    toggle("Visual");
    expect(drawn((o) => o.userData.geometry === true && !o.userData.collision)).toHaveLength(0);
    expect(collision().map((o) => o.userData.entity).sort()).toEqual(["finger_left", "finger_right", "palm"]);
    toggle("Collision");
    expect(collision()).toHaveLength(0);
  });

  it("shows the centre of mass, principal axes and ellipsoid only on the inertia layer", () => {
    expect(scene().getObjectByName("mass:palm")).toBeUndefined();
    toggle("Inertia");
    const palm = scene().getObjectByName("mass:palm")!;
    expect(local(palm).toArray().map((v) => +v.toFixed(4))).toEqual([0.004, 0.002, 0.048]);
    const ellipsoid = palm.getObjectByName("ellipsoid")!;
    // A uniform box's ellipsoid: semi-axes are the box's half sizes times sqrt(5/3).
    const half = [0.04, 0.025, 0.05].map((h) => h * Math.sqrt(5 / 3));
    const got = [...ellipsoid.scale.toArray()].sort((a, b) => a - b);
    half.sort((a, b) => a - b).forEach((h, i) => expect(got[i]).toBeCloseTo(h, 6));
    expect(screen.getByText(/Dot: centre of mass/)).toBeInTheDocument();
  });

  it("moves the jaws with the aperture and says what the pads see, without editing", () => {
    const slider = screen.getByRole("slider");
    const readout = () => within(screen.getByRole("group", { name: "Gripper" })).getByText("Pad to pad").nextElementSibling!.textContent;
    fireEvent.change(slider, { target: { value: "0" } });
    expect(readout()).toBe("0 m");
    const closedGap = jawY("finger_left") - jawY("finger_right");
    fireEvent.change(slider, { target: { value: "0.0425" } });
    expect(readout()).toBe("0.0425 m");
    // Each finger moves half the aperture: the jaws are 42.5 mm further apart than closed.
    expect(jawY("finger_left") - jawY("finger_right") - closedGap).toBeCloseTo(0.0425, 6);
    fireEvent.change(slider, { target: { value: "0.085" } });
    expect(readout()).toBe("0.085 m");
    expect(screen.getByText(/fully open/)).toBeInTheDocument();
    expect(screen.getByText(/Shown with the gripper at 0.085 m/)).toBeInTheDocument();
    expect(screen.getByText("Saved")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Back to the reference pose" }));
    expect(screen.queryByText(/Shown with the gripper/)).toBeNull();
  });

  it("keeps a sourced mass a user replaces, and puts it back", () => {
    fireEvent.click(document.querySelector('[role="treeitem"][data-id="finger_right"]')!);
    const mass = document.querySelector<HTMLInputElement>('[data-field="inertial.mass_kg"]')!;
    fireEvent.change(mass, { target: { value: "0.07" } });
    fireEvent.blur(mass);
    let saved = loadDraft()!.definition;
    expect(saved.links!.find((l) => l.id === "finger_right")!.inertial!.mass_kg).toBeCloseTo(0.07);
    expect(saved.provenance!["links.finger_right.inertial.mass_kg"].provenance).toBe("user");
    const replaced = screen.getByRole("group", { name: "Replaced values" });
    expect(within(replaced).getByText(/0.05 kg/)).toBeInTheDocument();
    fireEvent.click(within(replaced).getByRole("button", { name: /Put back/ }));
    saved = loadDraft()!.definition;
    expect(JSON.parse(JSON.stringify(saved))).toEqual(JSON.parse(JSON.stringify(definition)));
    expect(screen.getByText("Saved")).toBeInTheDocument();
  });
});
