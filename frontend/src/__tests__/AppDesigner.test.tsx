import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import * as THREE from "three";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchCategories, filterRobotsPage } from "../api";
import { App } from "../App";
import { forgetCatalog } from "../catalogStore";
import example from "../designerExample.json";
import { linkOf, readLink } from "../shareLink";

vi.mock("../api", async (orig) => ({
  ...(await orig<typeof import("../api")>()),
  fetchCategories: vi.fn(),
  filterRobotsPage: vi.fn(),
}));
vi.mock("../stage", () => ({
  createStage: () => ({ scene: new THREE.Scene(), redraw() {}, fit() {}, showGrid() {}, dispose() {} }),
}));

beforeEach(() => {
  forgetCatalog();
  window.history.replaceState(null, "", "/");
  vi.mocked(fetchCategories).mockResolvedValue([]);
  vi.mocked(filterRobotsPage).mockResolvedValue({ items: [], total: 0 });
  window.matchMedia = (() => ({ matches: false, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
});

describe("Robot Designer in the page", () => {
  it("has an address of its own that names nothing of what is open", () => {
    expect(linkOf({ view: "designer" })).toBe("#/designer");
    expect(readLink("#/designer")).toEqual({ view: "designer" });
    expect(readLink("#/designer?file=x")).toEqual({ view: "designer" });
  });

  it("opens from its link, and from the pages, beside Catalog and Assembly Builder", async () => {
    window.history.replaceState(null, "", "#/designer");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Robot Designer" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Robot Designer" })).toHaveAttribute("aria-current", "page");
    fireEvent.click(screen.getByRole("button", { name: "Catalog" }));
    await waitFor(() => expect(window.location.hash).toBe("#/catalog"));
    fireEvent.click(screen.getByRole("button", { name: "Robot Designer" }));
    await waitFor(() => expect(window.location.hash).toBe("#/designer"));
  });

  it("keeps a private file name out of the address and of the page session", async () => {
    window.history.replaceState(null, "", "#/designer");
    render(<App />);
    const secret = { ...example, id: "customer_gripper" };
    secret.links[1].geometry[0].mesh.path = "acme_confidential/finger_rev7.stl";
    const file = new File([JSON.stringify(secret)], "acme_confidential.json");
    Object.defineProperty(file, "arrayBuffer", { value: () => new Response(JSON.stringify(secret)).arrayBuffer() });
    const input = await waitFor(() => document.querySelector<HTMLInputElement>('input[type="file"]')!);
    await act(async () => fireEvent.change(input, { target: { files: [file] } }));
    await screen.findByRole("heading", { name: "Two-link test arm" });
    fireEvent.click(document.querySelector('[data-id="link1"]')!);
    expect(screen.getAllByText("acme_confidential/finger_rev7.stl").length).toBeGreaterThan(0);
    await waitFor(() => expect(window.location.hash).toBe("#/designer"));
    expect(window.location.href).not.toMatch(/acme|finger|customer/);
    expect(sessionStorage.getItem("rdsa-session")).not.toMatch(/acme|finger|customer/);
    expect(vi.mocked(filterRobotsPage).mock.calls.flat().map((c) => JSON.stringify(c)).join()).not.toMatch(/acme|finger/);
  });

  it("leaves a catalog address as it was, without loading the Designer", async () => {
    window.history.replaceState(null, "", "#/catalog?type=arm");
    render(<App />);
    await waitFor(() => expect(filterRobotsPage).toHaveBeenCalled());
    expect(window.location.hash).toBe("#/catalog?type=arm");
    expect(screen.queryByRole("tree")).toBeNull();
    expect(screen.getByRole("button", { name: "Catalog" })).toHaveAttribute("aria-current", "page");
  });
});
