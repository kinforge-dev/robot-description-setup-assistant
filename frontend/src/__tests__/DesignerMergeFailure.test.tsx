// A merge of my changes onto the agent's newer revision that fails (#455): the Designer keeps my
// work, my undo history and my choices, and says why, before it replaces anything. The drafts
// are the ZIPs rdsa/test/test_exchange.py exports (exchangeCases.json).
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import * as THREE from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Designer } from "../Designer";
import * as exchange from "../draftExchange";
import { loadDraft } from "../designerSession";
import cases from "./exchangeCases.json";

const failOnce = vi.hoisted(() => ({ armed: false }));
vi.mock("../draftExchange", async (original) => {
  const real = await original<typeof import("../draftExchange")>();
  return {
    ...real,
    resolve: (...args: Parameters<typeof real.resolve>) => {
      if (failOnce.armed) {
        failOnce.armed = false;
        throw new real.ExchangeError({ code: "DESIGNER_MERGE_BROKEN", severity: "error", message: "keeping your side would leave the definition broken", next_action: "Choose the newer revision for this conflict.", path: null });
      }
      return real.resolve(...args);
    },
  };
});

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

describe("a merge that fails (#455)", () => {
  it("keeps my work, undo history and choices, and merges once it can", async () => {
    expect(exchange.ExchangeError).toBeDefined();
    render(<Designer />);
    await openZip(cases.archive_base64, "cell.zip");
    await screen.findByRole("heading", { name: "Two-link test arm" });
    placeTcp();
    const mine = loadDraft()!;
    await openZip(cases.newer_base64, "cell-r3.zip");
    const dialog = await screen.findByRole("dialog");
    for (const group of within(dialog).getAllByRole("group")) fireEvent.click(within(group).getByLabelText(/Mine/));
    failOnce.armed = true;
    fireEvent.click(within(dialog).getByRole("button", { name: /Make my changes again/ }));

    // Refused: the dialog stays with my choices and says why; nothing of mine was replaced.
    expect(screen.getByRole("dialog")).toBe(dialog);
    expect(within(dialog).getByRole("alert")).toHaveTextContent(/broken. Choose the newer revision for this conflict. Your work is as it was./);
    for (const group of within(dialog).getAllByRole("group")) expect(within(group).getByLabelText(/Mine/)).toBeChecked();
    const after = loadDraft()!;
    expect(after.project?.revision).toBe(cases.revision);
    expect(after.definition).toEqual(mine.definition);
    expect(after.history).toEqual(mine.history);

    // The same choices merge on the next try.
    fireEvent.click(within(dialog).getByRole("button", { name: /Make my changes again/ }));
    expect(screen.queryByRole("dialog")).toBeNull();
    const merged = loadDraft()!;
    expect(merged.project?.revision).toBe(cases.newer_revision);
    expect(merged.definition.frames?.find((f) => f.id === "tool")?.transform?.translation_m).toEqual([0.2, 0.03, 0.05]);
    expect(sent).toEqual([]);
  });

  it("keeps my work when I cancel after a refused merge", async () => {
    render(<Designer />);
    await openZip(cases.archive_base64, "cell.zip");
    await screen.findByRole("heading", { name: "Two-link test arm" });
    placeTcp();
    const mine = loadDraft()!;
    await openZip(cases.newer_base64, "cell-r3.zip");
    const dialog = await screen.findByRole("dialog");
    for (const group of within(dialog).getAllByRole("group")) fireEvent.click(within(group).getByLabelText(/Mine/));
    failOnce.armed = true;
    fireEvent.click(within(dialog).getByRole("button", { name: /Make my changes again/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(loadDraft()!.definition).toEqual(mine.definition);
    // Undo still goes back through my own edits.
    fireEvent.click(screen.getByRole("button", { name: /Undo/ }));
    expect(loadDraft()!.definition).not.toEqual(mine.definition);
    expect(loadDraft()!.project?.revision).toBe(cases.revision);
  });
});
