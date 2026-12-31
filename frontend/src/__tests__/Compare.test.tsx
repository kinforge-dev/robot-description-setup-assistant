import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import * as THREE from "three";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchCategories, filterRobotsPage } from "../api";
import { App } from "../App";
import { forgetCatalog } from "../catalogStore";
import { Compare, compareOnService, meshAddresses, meshDigests } from "../Compare";
import afterText from "../compareExample/after.urdf?raw";
import beforeText from "../compareExample/before.urdf?raw";
import example from "../compareExample/diff.json";
import { linkOf, readLink } from "../shareLink";
import { parseSession } from "../session";

vi.mock("../api", async (orig) => ({
  ...(await orig<typeof import("../api")>()),
  fetchCategories: vi.fn(),
  filterRobotsPage: vi.fn(),
}));
vi.mock("../stage", () => ({
  createStage: () => ({ scene: new THREE.Scene(), redraw() {}, fit() {}, showGrid() {}, dispose() {} }),
}));

const file = (name: string, text: string) => new File([text], name, { type: "text/plain" });
const ok = (data: unknown) => Promise.resolve(new Response(JSON.stringify(data), { status: 200 }));

beforeEach(() => {
  forgetCatalog();
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
  vi.mocked(fetchCategories).mockResolvedValue([]);
  vi.mocked(filterRobotsPage).mockResolvedValue({ items: [], total: 0 });
  window.matchMedia = (() => ({ matches: false, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
  vi.restoreAllMocks();
});

async function openExample() {
  render(<Compare onClose={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: /Open the example/ }));
  return screen.findByRole("listbox", { name: "Changes by category" });
}

describe("the comparison view", () => {
  it("lists the changes by category and shows the numbers of the selected one", async () => {
    const list = await openExample();
    expect(within(list).getByRole("heading", { name: "Physical (2)" })).toBeInTheDocument();
    const [moved, removed] = within(list).getAllByRole("option");
    expect(moved).toHaveTextContent("Changed: the origin of joint palm_joint moved 15 mm");
    expect(removed).toHaveTextContent("Removed: link palm no longer has its collision box");
    fireEvent.click(moved);
    const details = screen.getByRole("complementary", { name: "Details" });
    expect(within(details).getByText("(0, 0, 20) mm")).toBeInTheDocument();
    expect(within(details).getByText("(0, 0, 35) mm")).toBeInTheDocument();
    expect(within(details).getByText("(0, 0, 15) mm")).toBeInTheDocument();
    expect(within(details).getByText("0.001 mm")).toBeInTheDocument();
    expect(within(details).getAllByText("15 mm")).toHaveLength(2); // the tcp at zero and at home
    fireEvent.change(within(details).getByLabelText("Length"), { target: { value: "m" } });
    expect(within(details).getByText("(0, 0, 0.015) m")).toBeInTheDocument();
  });

  it("moves through the changes with the keyboard", async () => {
    const list = await openExample();
    const [first, second] = within(list).getAllByRole("option");
    expect(first).toHaveAttribute("tabindex", "0");
    fireEvent.keyDown(first, { key: "ArrowDown" });
    expect(second).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(second, { key: "Home" });
    expect(first).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(first, { key: "End" });
    expect(second).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(second, { key: "Escape" });
    expect(second).toHaveAttribute("aria-selected", "false");
  });

  it("shows a removed collision box with the visual geometry hidden, and goes back after", async () => {
    const list = await openExample();
    const [moved, removed] = within(list).getAllByRole("option");
    const visual = screen.getByRole("checkbox", { name: "Visual" });
    const collision = screen.getByRole("checkbox", { name: "Collision" });
    expect([visual, collision].map((b) => (b as HTMLInputElement).checked)).toEqual([true, false]);
    fireEvent.click(removed);
    expect([visual, collision].map((b) => (b as HTMLInputElement).checked)).toEqual([false, true]);
    fireEvent.click(moved);
    expect([visual, collision].map((b) => (b as HTMLInputElement).checked)).toEqual([true, false]);
  });

  it("gives the whole result as text, and a legend in words", async () => {
    await openExample();
    expect(screen.getByLabelText("Legend")).toHaveTextContent("Before: see-through wireframe, dashed triads");
    fireEvent.click(screen.getByRole("button", { name: /Text/ }));
    const text = screen.getByRole("region", { name: "The comparison as text" });
    expect(text).toHaveTextContent("Status: changed");
    expect(text).toHaveTextContent("tcp at home: changed, moved 15 mm, from palm_joint origin.xyz");
  });

  it("shows the modes, and splits the view in two with one label each", async () => {
    await openExample();
    fireEvent.click(screen.getByRole("radio", { name: /Split/ }));
    expect(screen.getByRole("radio", { name: /Split/ })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText("Before", { selector: ".compare-side-label" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: /Isolate/ }));
    expect(screen.getByRole("radio", { name: /Isolate/ })).toHaveAttribute("aria-checked", "true");
  });

  it("does not overlay a pairing that is a guess, and offers to pair them", async () => {
    const fetchMock = vi.spyOn(window, "fetch").mockImplementation(() => ok(example));
    const unsure = {
      ...example,
      status: "unknown",
      matches: [{ kind: "link", before: "palm", after: "hand", by: "suggested", certain: false }],
      changes: [{ ...example.changes[1] }],
      diagnostics: [{ code: "LINK_MATCH_UNCERTAIN", category: "input", severity: "warning", entity: "palm", observed: ["hand"], message: "link palm is not in the candidate" }],
    };
    const list = await openExample();
    fireEvent.change(document.querySelector('input[accept=".json,application/json"]')!, { target: { files: [file("diff.json", JSON.stringify(unsure))] } });
    await waitFor(() => expect(within(list).getByText("pairing uncertain")).toBeInTheDocument());
    fireEvent.click(within(list).getByRole("option"));
    expect(screen.getByRole("complementary", { name: "Details" })).toHaveTextContent("Not overlaid");
    expect(screen.getByLabelText("Legend")).toHaveTextContent("Links paired by a guess are left out here");
    fireEvent.click(screen.getByRole("button", { name: "Compare palm as hand" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(JSON.parse(fetchMock.mock.calls[0][1]!.body as string).rename).toEqual({ palm: "hand" });
  });

  it("asks the service when both files are opened, and says when it cannot be reached", async () => {
    const fetchMock = vi.spyOn(window, "fetch").mockImplementationOnce(() => Promise.reject(new TypeError("offline"))).mockImplementation(() => ok(example));
    render(<Compare onClose={() => {}} />);
    const [beforeInput, afterInput] = document.querySelectorAll<HTMLInputElement>('input[accept=".urdf,.xml,text/xml"]');
    fireEvent.change(beforeInput, { target: { files: [file("a.urdf", beforeText)] } });
    fireEvent.change(afterInput, { target: { files: [file("b.urdf", afterText)] } });
    expect(await screen.findByText(/could not be reached/)).toBeInTheDocument();
    fireEvent.change(document.querySelector('input[accept=".urdf,.xml,text/xml"]')!, { target: { files: [file("a.urdf", beforeText)] } });
    expect(await screen.findByText(/Compared a.urdf with b.urdf: changed/)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("says when a comparison file is of other files", async () => {
    await openExample();
    fireEvent.change(document.querySelector('input[accept=".json,application/json"]')!, {
      target: { files: [file("diff.json", JSON.stringify({ ...example, before: { ...example.before, urdf_sha256: "0".repeat(64) } }))] },
    });
    expect(await screen.findByText(/made of other files than before.urdf/)).toBeInTheDocument();
    fireEvent.change(document.querySelector('input[accept=".json,application/json"]')!, { target: { files: [file("x.json", "{}")] } });
    expect(await screen.findByText(/not a model comparison/)).toBeInTheDocument();
  });

  it("keeps working when a revision cannot be read, and tries again", async () => {
    vi.spyOn(window, "fetch").mockImplementation(() => ok(example));
    await openExample();
    fireEvent.change(document.querySelector('input[accept=".urdf,.xml,text/xml"]')!, { target: { files: [file("broken.urdf", "<robot")] } });
    expect(await screen.findByRole("alert")).toHaveTextContent("not URDF");
    expect(screen.getByRole("listbox", { name: "Changes by category" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Try again/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("not URDF");
  });

  it("frees both revisions when it closes", async () => {
    const { unmount } = render(<Compare onClose={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /Open the example/ }));
    await screen.findByRole("listbox");
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(() => unmount()).not.toThrow();
  });
});

describe("talking to the service", () => {
  it("reads the mesh addresses of a URDF without parsing it as a document", () => {
    const text = `<robot><link name="a"><visual><geometry><mesh scale="1 1 1" filename="package://p/a&amp;b.stl"/></geometry></visual>
      <collision><geometry><mesh filename='meshes/c.obj' /></geometry></collision><visual><geometry><mesh filename="package://p/a&amp;b.stl"/></geometry></visual></link></robot>`;
    expect(meshAddresses(text)).toEqual(["package://p/a&b.stl", "meshes/c.obj"]);
    expect(meshAddresses("<robot/>")).toEqual([]);
  });

  it("sends both texts with the digests of the meshes it was given", async () => {
    const text = '<robot name="m"><link name="a"><visual><geometry><mesh filename="package://p/a.stl"/></geometry></visual></link></robot>';
    const meshes = new Map([["a.stl", new TextEncoder().encode("abc")]]);
    expect(await meshDigests(text, meshes)).toEqual({ "package://p/a.stl": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad" });
    const fetchImpl = vi.fn(() => ok(example));
    const diff = await compareOnService(text, text, meshes, {}, fetchImpl as unknown as typeof fetch);
    expect(diff.status).toBe("changed");
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/compare");
    expect(JSON.parse(init.body as string).before_meshes).toEqual({ "package://p/a.stl": expect.any(String) });
    const refused = vi.fn(() => Promise.resolve(new Response(JSON.stringify({ detail: { message: "too big" } }), { status: 422 })));
    await expect(compareOnService(text, text, meshes, {}, refused as unknown as typeof fetch)).rejects.toThrow("too big");
  });
});

describe("its place in the page", () => {
  it("has an address of its own, without the files", () => {
    expect(linkOf({ view: "designer", compare: true })).toBe("#/designer/compare");
    expect(readLink("#/designer/compare")).toEqual({ view: "designer", compare: true });
    expect(readLink("#/designer")).toEqual({ view: "designer" });
    expect(parseSession(JSON.stringify({ version: 1, view: "designer", compare: true })).compare).toBe(true);
    expect(parseSession(JSON.stringify({ version: 1, view: "designer", compare: "yes" })).compare).toBeUndefined();
  });

  it("opens from the Designer and goes back", async () => {
    window.history.replaceState(null, "", "#/designer");
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: /Compare two revisions/ }));
    expect(await screen.findByRole("heading", { name: "Compare revisions" })).toBeInTheDocument();
    await waitFor(() => expect(window.location.hash).toBe("#/designer/compare"));
    fireEvent.click(screen.getByRole("button", { name: /Back to the Designer/ }));
    expect(await screen.findByRole("heading", { name: "Robot Designer" })).toBeInTheDocument();
    await waitFor(() => expect(window.location.hash).toBe("#/designer"));
  });

  it("opens from its link", async () => {
    window.history.replaceState(null, "", "#/designer/compare");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Compare revisions" })).toBeInTheDocument();
  });
});
