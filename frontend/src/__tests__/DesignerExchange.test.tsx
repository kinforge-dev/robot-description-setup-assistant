// The Robot Designer's side of handing a draft to and from an agent (#304), in the page. The
// draft is the ZIP rdsa/test/test_exchange.py exports (exchangeCases.json).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import * as THREE from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Designer } from "../Designer";
import { loadDraft } from "../designerSession";
import cases from "./exchangeCases.json";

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

const bytes = (b64: string) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
const file = (data: BlobPart, name: string) => {
  const f = new File([data], name);
  Object.defineProperty(f, "arrayBuffer", { value: () => new Response(data).arrayBuffer() });
  return f;
};
const projectInput = () => document.querySelector<HTMLInputElement>('input[type="file"][accept*=".zip"]')!;
const openZip = async (b64: string, name: string) => {
  await act(async () => fireEvent.change(projectInput(), { target: { files: [file(bytes(b64), name)] } }));
};
const questions = () => screen.getByRole("heading", { name: /Questions from revision/ }).parentElement!;

/** Every way a page could send something: none may be used. */
let sent: string[] = [];
let downloads: Blob[] = [];
beforeEach(() => {
  sent = [];
  downloads = [];
  sessionStorage.clear();
  window.matchMedia = (() => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} })) as unknown as typeof window.matchMedia;
  vi.stubGlobal("fetch", vi.fn((url: unknown) => (sent.push(`fetch ${String(url)}`), Promise.reject(new Error("offline")))));
  vi.spyOn(XMLHttpRequest.prototype, "open").mockImplementation(function (_m: string, url: string | URL) {
    sent.push(`xhr ${String(url)}`);
  });
  vi.stubGlobal("WebSocket", vi.fn((url: unknown) => sent.push(`ws ${String(url)}`)));
  Object.defineProperty(navigator, "sendBeacon", { configurable: true, value: vi.fn((url: unknown) => (sent.push(`beacon ${String(url)}`), true)) });
  URL.createObjectURL = vi.fn((blob: Blob) => (downloads.push(blob), "blob:download"));
  URL.revokeObjectURL = vi.fn();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/** Place the TCP as the engineer would, by typing it in the inspector. */
const placeTcp = () => {
  fireEvent.click(document.querySelector('[role="treeitem"][data-id="tool"]')!);
  const type = (label: string, value: string) => {
    const input = screen.getByLabelText(label);
    fireEvent.change(input, { target: { value } });
    fireEvent.keyDown(input, { key: "Enter" });
  };
  type("Position x", "0.2");
  type("Position y", "0.03");
  type("Position z", "0.05");
  type("Roll, pitch, yaw x", "0");
  type("Roll, pitch, yaw y", "90");
  type("Roll, pitch, yaw z", "0");
};

describe("a draft from an agent in the Designer (#304)", () => {
  it("shows the agent's questions, takes the answers and a source, and writes a change file, offline", async () => {
    render(<Designer />);
    await openZip(cases.archive_base64, "cell.zip");
    expect(await screen.findByRole("heading", { name: "Two-link test arm" })).toBeInTheDocument();
    expect(document.querySelector(".designer-meta")).toHaveTextContent(`project Cell, revision ${cases.revision} · files only, no agent connection`);
    expect(questions()).toHaveTextContent("0 of 2 answered");

    // A question focuses its field: the TCP's transform.
    fireEvent.click(within(questions()).getByRole("button", { name: /transform/ }));
    expect(document.querySelector('[role="treeitem"][aria-selected="true"]')).toHaveAttribute("data-id", "tool");
    placeTcp();
    expect(questions()).toHaveTextContent("1 of 2 answered");
    const source = within(questions()).getByLabelText("Source of the answer");
    fireEvent.change(source, { target: { value: "cell drawing 4711 rev B" } });
    fireEvent.blur(source);
    expect(loadDraft()?.definition.provenance?.["frames.tool.transform"]).toEqual({ provenance: "user", source: "cell drawing 4711 rev B" });

    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Export change" })));
    await waitFor(() => expect(downloads).toHaveLength(1));
    const change = JSON.parse(await downloads[0].text());
    expect(change).toMatchObject({ schema: "rdsa.draft-change", project_id: "cell", expected_revision: cases.revision });
    expect(change.edits.map((e: { path: string }) => e.path)).toContain("two_link_arm/frames/tool/transform");
    expect(change.answers).toEqual([
      { code: "DEFINITION_MISSING_TRANSFORM", path: "two_link_arm/frames/tool/transform", asked_at_revision: cases.revision, source: "cell drawing 4711 rev B" },
    ]);
    expect(screen.getByRole("status")).toHaveTextContent(/apply_draft_change. Nothing was sent anywhere/);
    expect(sent).toEqual([]);
  });

  it("keeps my work when the file is not newer than the revision I am on", async () => {
    render(<Designer />);
    await openZip(cases.archive_base64, "cell.zip");
    await screen.findByRole("heading", { name: "Two-link test arm" });
    placeTcp();
    await openZip(cases.archive_base64, "cell-again.zip");
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAccessibleName(`This file is revision ${cases.revision}, not newer than your revision ${cases.revision}`);
    fireEvent.click(within(dialog).getByRole("button", { name: "Keep my work" }));
    expect(loadDraft()?.definition.frames?.find((f) => f.id === "tool")?.transform).toEqual({ translation_m: [0.2, 0.03, 0.05], rpy_rad: [0, Math.PI / 2, 0] });
  });

  it("makes my changes again on the agent's newer revision once every conflict has a side", async () => {
    render(<Designer />);
    await openZip(cases.archive_base64, "cell.zip");
    await screen.findByRole("heading", { name: "Two-link test arm" });
    placeTcp();
    await openZip(cases.newer_base64, "cell-r3.zip");
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAccessibleName(`Revision ${cases.newer_revision} is newer than your revision ${cases.revision}`);
    const apply = within(dialog).getByRole("button", { name: /Make my changes again/ });
    expect(apply).toBeDisabled();
    const transform = within(dialog).getByRole("group", { name: "two_link_arm/frames/tool/transform" });
    fireEvent.click(within(transform).getByLabelText(/Mine/));
    for (const group of within(dialog).getAllByRole("group")) if (group !== transform) fireEvent.click(within(group).getByLabelText(/Mine/));
    expect(apply).toBeEnabled();
    fireEvent.click(apply);
    const draft = loadDraft()!;
    expect(draft.project?.revision).toBe(cases.newer_revision);
    expect(draft.definition.name).toBe("Renamed by the agent");
    expect(draft.definition.frames?.find((f) => f.id === "tool")?.transform?.translation_m).toEqual([0.2, 0.03, 0.05]);
    // Undo shows the newer revision as the agent left it.
    fireEvent.click(screen.getByRole("button", { name: /Undo/ }));
    expect(loadDraft()?.definition.frames?.find((f) => f.id === "tool")?.transform?.translation_m).toEqual([0.25, 0, 0.05]);
    expect(sent).toEqual([]);
  });

  it("asks before it draws a relinked file the project has no record of", async () => {
    render(<Designer />);
    await openZip(cases.archive_base64, "cell.zip");
    await screen.findByRole("heading", { name: "Two-link test arm" });
    const files = screen.getByRole("heading", { name: /Files to relink/ }).parentElement!;
    expect(files).toHaveTextContent("Files to relink (2)");
    fireEvent.click(within(files).getAllByRole("button", { name: /Relink/ })[1]);
    await act(async () => fireEvent.change(within(files).getByLabelText("File to relink"), { target: { files: [file("solid x\nendsolid x\n", "link1.stl")] } }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAccessibleName("Use this file for meshes/link1.stl?");
    fireEvent.click(within(dialog).getByRole("button", { name: "Use it to view only" }));
    expect(files).toHaveTextContent("Files to relink (1)");
    expect(files).toHaveTextContent("relinked for viewing; not the recorded file");
    expect(sent).toEqual([]);
  });
});
