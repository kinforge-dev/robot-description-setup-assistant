// A project ZIP of several components, opened from the Designer's start screen, asks which
// component to open (#426). The #300 demo robot's project holds an arm and its jaws.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import * as THREE from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Designer } from "../Designer";
import cases from "./projectArchiveCases.json";

vi.mock("../stage", () => ({
  createStage: () => ({
    scene: new THREE.Scene(),
    canvas: document.createElement("canvas"),
    camera: new THREE.PerspectiveCamera(),
    redraw: vi.fn(),
    fit: vi.fn(),
    showGrid: vi.fn(),
    dispose: vi.fn(),
  }),
}));

// The archive the server wrote, read as it is, with a second component beside the first.
vi.mock("../projectArchive", async (original) => {
  const real = await original<typeof import("../projectArchive")>();
  return {
    ...real,
    openArchive: async (bytes: Uint8Array) => {
      const archive = await real.openArchive(bytes);
      const [first] = Object.values(archive.components);
      // The #300 authoring leaves a component's name empty, as here.
      return { ...archive, components: { ...archive.components, second_arm: { ...first, id: "second_arm", name: "" } } };
    },
  };
});

const file = (data: BlobPart, name: string) => {
  const f = new File([data], name);
  Object.defineProperty(f, "arrayBuffer", { value: () => new Response(data).arrayBuffer() });
  return f;
};

beforeEach(() => {
  sessionStorage.clear();
  window.matchMedia = ((query: string) => ({ matches: false, media: query, addEventListener: () => {}, removeEventListener: () => {} })) as unknown as typeof window.matchMedia;
});
afterEach(cleanup);

describe("a project of two components", () => {
  it("asks which one to open on the start screen, and opens the one chosen", async () => {
    render(<Designer />);
    expect(screen.getByRole("button", { name: /Open a definition or project/ })).toBeInTheDocument();
    const project = Uint8Array.from(atob(cases.archive_base64), (c) => c.charCodeAt(0));
    const input = document.querySelector<HTMLInputElement>('input[type="file"][accept*=".zip"]')!;
    await act(async () => fireEvent.change(input, { target: { files: [file(project, "demo.zip")] } }));
    const dialog = await screen.findByRole("dialog", { name: "Which component?" });
    // A component without a name is offered by its id, not as an empty button.
    fireEvent.click(within(dialog).getByRole("button", { name: "second_arm" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Opened second_arm, revision 3.");
    expect(screen.queryByRole("dialog", { name: "Which component?" })).toBeNull();
  });
});
