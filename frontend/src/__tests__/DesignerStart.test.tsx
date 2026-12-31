// Samples, starting over without losing work, and the problem report in the Robot Designer (#332).
// This is the browser half of docs/getting-started.md, run in CI.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import * as THREE from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Designer } from "../Designer";
import { loadDraft } from "../designerSession";
import jaws from "../samples/jaws_85.json";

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

let downloads: { name: string; text: Promise<string> }[] = [];
beforeEach(() => {
  downloads = [];
  sessionStorage.clear();
  window.matchMedia = (() => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} })) as unknown as typeof window.matchMedia;
  URL.createObjectURL = vi.fn((blob: Blob) => {
    downloads.push({ name: "", text: blob.text() });
    return "blob:x";
  });
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    downloads[downloads.length - 1].name = this.download;
  });
  render(<Designer />);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const openSample = (title: string) => fireEvent.click(screen.getByRole("button", { name: `Open the sample ${title}` }));
const diagnostics = () => document.querySelector<HTMLElement>(".designer-diagnostics")!;
const editName = (value: string) => {
  const name = document.querySelector<HTMLInputElement>('[data-field="name"]')!;
  fireEvent.change(name, { target: { value } });
  fireEvent.blur(name);
};

describe("first session in the Robot Designer", () => {
  it("opens each sample with the problem it has on purpose", () => {
    openSample("Two-link arm");
    expect(within(diagnostics()).getByRole("button", { name: /DEFINITION_MISSING_UNIT/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Start over/ }));
    openSample("Parallel jaws, 85 mm");
    expect(within(diagnostics()).getAllByRole("button", { name: /DEFINITION_MISSING_LIMIT/ }).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: /Start over/ }));
    openSample("Two-link arm, collision file missing");
    const relink = within(diagnostics()).getByRole("heading", { name: /Files to relink/ }).parentElement!;
    expect(relink).toHaveTextContent("meshes/link1_collision.stl");
    expect(screen.getByText(/Partial geometry/)).toBeInTheDocument();
  });

  it("asks before unsaved changes go, and can keep a copy first", async () => {
    openSample("Two-link arm");
    editName("My arm");
    fireEvent.click(screen.getByRole("button", { name: /Start over/ }));
    const dialog = screen.getByRole("dialog", { name: "Start over?" });
    // Keep editing: nothing changed.
    fireEvent.click(within(dialog).getByRole("button", { name: "Keep editing" }));
    expect(screen.getByRole("heading", { name: "My arm" })).toBeInTheDocument();
    expect(loadDraft()!.definition.name).toBe("My arm");
    // A copy as it is, then start over.
    fireEvent.click(screen.getByRole("button", { name: /Start over/ }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: /Download two_link_arm as it is/ }));
    expect(downloads.map((d) => d.name)).toEqual(["two_link_arm-unsaved.json"]);
    expect(JSON.parse(await downloads[0].text).name).toBe("My arm");
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Start over without my changes" }));
    expect(screen.getByRole("region", { name: "Samples" })).toBeInTheDocument();
    expect(loadDraft()).toBeNull();
  });

  it("asks before another file replaces unsaved changes", async () => {
    openSample("Two-link arm");
    editName("My arm");
    const text = JSON.stringify(jaws);
    const file = new File([text], "jaws_85.json", { type: "application/json" });
    Object.defineProperty(file, "arrayBuffer", { value: () => new Response(text).arrayBuffer() });
    Object.defineProperty(file, "text", { value: () => Promise.resolve(text) });
    await act(async () => fireEvent.change(document.querySelector<HTMLInputElement>('.designer-bar input[type="file"]')!, { target: { files: [file] } }));
    const dialog = await screen.findByRole("dialog", { name: "Open Parallel jaws, 85 mm?" });
    expect(screen.getByRole("heading", { name: "My arm" })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Open without my changes" }));
    expect(screen.getByRole("heading", { name: "Parallel jaws, 85 mm" })).toBeInTheDocument();
    expect(screen.getByText("Saved")).toBeInTheDocument();
  });

  it("starts over at once when nothing is unsaved", () => {
    openSample("Two-link arm");
    fireEvent.click(screen.getByRole("button", { name: /Start over/ }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("region", { name: "Samples" })).toBeInTheDocument();
  });

  it("shows the problem report in full before saving it, without names", async () => {
    openSample("Parallel jaws, 85 mm");
    fireEvent.click(screen.getByRole("button", { name: /Report a problem/ }));
    const dialog = screen.getByRole("dialog", { name: "Report a problem" });
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "The slider jumps" } });
    const preview = within(dialog).getByLabelText("Report as it will be saved").textContent!;
    for (const leak of ["jaws_demo", "Parallel jaws", "finger_left", "palm", "finger_pad.stl", "datasheet"]) expect(preview).not.toContain(leak);
    expect(preview).toContain("DEFINITION_MISSING_LIMIT");
    expect(preview).toContain("The slider jumps");
    fireEvent.click(within(dialog).getByRole("button", { name: "Save the report" }));
    expect(downloads.map((d) => d.name)).toEqual(["rdsa-problem-report.json"]);
    expect(await downloads[0].text).toBe(preview);
  });
});
