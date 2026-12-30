import { afterEach, describe, expect, it, vi } from "vitest";
import type { CustomPart } from "../custom";

const part = { id: "custom_x_0001", name: "X", type: "end_effector", files: [] } as unknown as CustomPart;

vi.mock("../customMesh", () => ({ registerMeshes: vi.fn(), forgetMeshes: vi.fn() }));

/** An IndexedDB whose open() fails, as in a private window that forbids it. */
function brokenIndexedDB() {
  return {
    open: () => {
      const request: Record<string, unknown> = { error: new Error("storage is off") };
      setTimeout(() => (request.onerror as () => void)());
      return request;
    },
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

describe("the parts in this browser", () => {
  it("are for this page only where the browser keeps nothing, which is no error", async () => {
    const store = await import("../customStore");
    expect(await store.addPart(part)).toEqual({
      saved: false,
      reason: "this browser keeps no data for this page",
    });
    expect(store.storageProblem()).toBeNull();
    expect((await store.customParts()).has(part.id)).toBe(true);
  });

  it("say why when the browser storage fails", async () => {
    vi.stubGlobal("indexedDB", brokenIndexedDB());
    const store = await import("../customStore");
    expect((await store.customParts()).size).toBe(0);
    expect(store.storageProblem()).toMatch(/could not be read from this browser: storage is off/);
    expect(await store.addPart(part)).toEqual({ saved: false, reason: "storage is off" });
    await expect(store.deletePart(part.id)).rejects.toThrow("storage is off");
    expect((await store.customParts()).has(part.id)).toBe(true); // it would come back
  });
});
