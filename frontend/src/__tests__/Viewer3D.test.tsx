import { act, fireEvent, render, screen } from "@testing-library/react";
import * as THREE from "three";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { LiveState } from "../liveJoints";
import type { Stage } from "../stage";
import { Viewer3D } from "../Viewer3D";

// jsdom has no WebGL, so each scene gets a stage that only records what it is told.
const stages: (Stage & { grid: boolean })[] = [];
vi.mock("../stage", () => ({
  createStage: () => {
    const stage = {
      scene: new THREE.Scene(),
      grid: true,
      redraw: vi.fn(),
      fit: vi.fn(),
      showGrid: vi.fn((on: boolean) => (stage.grid = on)),
      dispose: vi.fn(),
    };
    stages.push(stage);
    return stage;
  },
}));

// Every mesh is a GLB whose answer the test gives when it wants.
const meshes: { ok: (gltf: { scene: THREE.Object3D }) => void }[] = [];
vi.mock("../meshOpt", () => ({
  loadManifest: () => Promise.resolve(new Map()),
  optGlbUrl: (path: string) => `${path}.glb`,
  getGltfLoader: () => ({
    loadAsync: () => new Promise((ok) => meshes.push({ ok })),
  }),
}));

const joint = (name: string, x: number) => `
  <joint name="${name}" type="revolute">
    <parent link="base"/><child link="${name}_link"/>
    <origin xyz="${x} 0 0"/><axis xyz="0 0 1"/>
    <limit lower="-1" upper="1" effort="1" velocity="1"/>
  </joint>
  <link name="${name}_link"/>`;
const box = '<visual><geometry><box size="1 1 1"/></geometry></visual>';
const mesh = '<visual><geometry><mesh filename="package://p/m.stl"/></geometry></visual>';
const robot = (inside: string, x = 0) =>
  `<robot name="r"><link name="base">${inside}</link>${joint("j1", x)}</robot>`;

const button = (name: string) => screen.getByRole("button", { name });

beforeEach(() => {
  stages.length = 0;
  meshes.length = 0;
});

describe("a new scene", () => {
  it("keeps the grid off for a model without meshes", () => {
    render(<Viewer3D urdfXml={robot(box)} meshBase="/meshes" />);
    fireEvent.click(button("Grid"));
    expect(stages[stages.length - 1].grid).toBe(false);

    // The collision shapes load the model again, on the same stage (#196).
    fireEvent.click(button("Collision shapes"));
    expect(stages).toHaveLength(1);
    expect(stages[0].scene.children).toHaveLength(1);
    expect(stages[0].grid).toBe(false);
    expect(button("Grid")).toHaveAttribute("aria-pressed", "false");
  });

  it("keeps the camera where it is when a mesh comes after the safety net", async () => {
    vi.useFakeTimers();
    try {
      render(<Viewer3D urdfXml={robot(mesh)} meshBase="/meshes" />);
      await act(async () => {}); // the manifest
      expect(meshes).toHaveLength(1);
      act(() => void vi.advanceTimersByTime(15001));
      const stage = stages[stages.length - 1];
      expect(stage.fit).toHaveBeenCalledTimes(1);

      await act(async () => meshes[0].ok({ scene: new THREE.Group() }));
      expect(stage.fit).toHaveBeenCalledTimes(1);
      expect(stage.redraw).toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("one stage (#196)", () => {
  it("stays when the model changes, and goes with the viewer", () => {
    const { rerender, unmount } = render(<Viewer3D urdfXml={robot(box)} meshBase="/meshes" />);
    rerender(<Viewer3D urdfXml={robot(box, 2)} meshBase="/meshes" />);
    expect(stages).toHaveLength(1);
    expect(stages[0].scene.children).toHaveLength(1); // only the new model
    unmount();
    expect(stages[0].dispose).toHaveBeenCalledTimes(1);
  });
});

describe("moving another robot anyway", () => {
  it("holds when the collision shapes load the scene again", () => {
    const live: LiveState = {
      joints: { j1: 0.5 },
      ages: { j1: 0 },
      description: robot(box, 3), // the joint is somewhere else
    };
    render(<Viewer3D urdfXml={robot(box)} meshBase="/meshes" live={live} />);
    expect(screen.getByText(/is of another robot/)).toBeInTheDocument();
    fireEvent.click(button("Move it anyway"));
    expect(screen.getByText(/Live from/)).toBeInTheDocument();

    fireEvent.click(button("Collision shapes"));
    expect(stages).toHaveLength(1);
    expect(screen.queryByText(/is of another robot/)).toBeNull();
    expect(screen.getByText(/Live from/)).toBeInTheDocument();
  });
});
