// The engineer's part of one handoff from an agent to the Designer and back (#476): an edit of
// the TCP against the agent's deletion of it, through the page. The two revisions are the ZIPs
// rdsa/test/test_conformance_handoff.py writes (handoffCases.json); this test writes the change
// files and the definition the page ends with (handoffChange.json, with RDSA_WRITE_CASES=1),
// which that Python test applies through a new MCP server process.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import * as THREE from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Designer } from "../Designer";
import { loadDraft } from "../designerSession";
import cases from "./handoffCases.json";
import committed from "./handoffChange.json";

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
const tool = () => loadDraft()?.definition.frames?.find((f) => f.id === cases.frame);

let sent: string[] = [];
let downloads: Blob[] = [];
beforeEach(() => {
  sent = [];
  downloads = [];
  sessionStorage.clear();
  window.matchMedia = (() => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} })) as unknown as typeof window.matchMedia;
  vi.stubGlobal("fetch", vi.fn((url: unknown) => (sent.push(`fetch ${String(url)}`), Promise.reject(new Error("offline")))));
  vi.stubGlobal("WebSocket", vi.fn((url: unknown) => sent.push(`ws ${String(url)}`)));
  URL.createObjectURL = vi.fn((blob: Blob) => (downloads.push(blob), "blob:download"));
  URL.revokeObjectURL = vi.fn();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/** Move the TCP as the engineer would, by typing in the inspector (degrees for angles). */
const moveTcp = () => {
  fireEvent.click(document.querySelector(`[role="treeitem"][data-id="${cases.frame}"]`)!);
  const type = (label: string, value: number) => {
    const input = screen.getByLabelText(label);
    fireEvent.change(input, { target: { value: String(value) } });
    fireEvent.keyDown(input, { key: "Enter" });
  };
  const [x, y, z] = cases.typed.translation_m;
  type("Position x", x);
  type("Position y", y);
  type("Position z", z);
  const [r, p, w] = cases.typed.rpy_rad.map((v) => (v * 180) / Math.PI);
  type("Roll, pitch, yaw x", r);
  type("Roll, pitch, yaw y", p);
  type("Roll, pitch, yaw z", w);
};

const exportChange = async () => {
  const before = downloads.length;
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Export change" })));
  await waitFor(() => expect(downloads).toHaveLength(before + 1));
  return JSON.parse(await downloads[before].text());
};

describe("an edit of the TCP against the agent's deletion of it (#476)", () => {
  it("keeps my work when I cancel, puts my frame back when I keep mine, and exports each change", async () => {
    render(<Designer />);
    await openZip(cases.archive_base64, "cell-r2.zip");
    await screen.findByRole("heading", { name: "Two-link test arm" });
    moveTcp();
    expect(tool()?.transform?.translation_m).toEqual(cases.typed.translation_m);
    const stale = await exportChange();
    expect(stale).toMatchObject({ project_id: cases.project_id, expected_revision: cases.revision });

    // The agent's newer revision deleted the frame I moved: one conflict, mine or theirs.
    await openZip(cases.newer_base64, "cell-r3.zip");
    let dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAccessibleName(`Revision ${cases.newer_revision} is newer than your revision ${cases.revision}`);
    const groups = within(dialog).getAllByRole("group");
    expect(groups.map((g) => g.getAttribute("aria-label") ?? within(g).getByText(/frames/).textContent)).toEqual([`${cases.component}/frames/${cases.frame}`]);
    expect(within(dialog).getByRole("button", { name: /Make my changes again/ })).toBeDisabled();
    // Cancelling the choice keeps everything I did, on the revision I was on.
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(loadDraft()?.project?.revision).toBe(cases.revision);
    expect(tool()?.transform?.translation_m).toEqual(cases.typed.translation_m);

    await openZip(cases.newer_base64, "cell-r3.zip");
    dialog = await screen.findByRole("dialog");
    fireEvent.click(within(within(dialog).getAllByRole("group")[0]).getByLabelText(/Mine/));
    fireEvent.click(within(dialog).getByRole("button", { name: /Make my changes again/ }));
    expect(loadDraft()?.project?.revision).toBe(cases.newer_revision);
    expect(tool()).toMatchObject({ id: cases.frame, link: "link1", role: "tcp" });
    expect(tool()?.transform?.translation_m).toEqual(cases.typed.translation_m);
    const change = await exportChange();
    expect(change).toMatchObject({ project_id: cases.project_id, expected_revision: cases.newer_revision });
    expect(sent).toEqual([]);

    const found = { written_by: "frontend/src/__tests__/DesignerHandoff.test.tsx", stale_change: stale, change, definition: loadDraft()!.definition };
    const node = (globalThis as { process?: { env: Record<string, string | undefined>; cwd(): string } }).process;
    if (node?.env.RDSA_WRITE_CASES === "1") {
      const fs = await import(/* @vite-ignore */ ["node", "fs"].join(":"));
      fs.writeFileSync(`${node.cwd()}/src/__tests__/handoffChange.json`, `${JSON.stringify(found, null, 2)}\n`); // run from frontend/
    } else expect(JSON.parse(JSON.stringify(found))).toEqual(committed);
  });
});
