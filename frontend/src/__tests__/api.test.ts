import { afterEach, describe, expect, it, vi } from "vitest";
import {
  downloadPackage,
  fetchCategories,
  fetchUrdf,
  filterRobots,
  filterRobotsPage,
  imageUrl,
  ModelChanged,
  packageUrl,
  reason,
} from "../api";

describe("fetchUrdf", () => {
  it("returns the parsed URDF response", async () => {
    const fakeFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        urdf_xml: "<robot/>",
        mesh_base: "/meshes",
      }),
    });
    const result = await fetchUrdf({ arm: "ur3" }, fakeFetch as unknown as typeof fetch);
    expect(fakeFetch).toHaveBeenCalledWith("/api/assembly/urdf?arm=ur3");
    expect(result.urdf_xml).toBe("<robot/>");
    expect(result.mesh_base).toBe("/meshes");
  });

  it("throws on a non-ok response", async () => {
    const fakeFetch = vi.fn().mockResolvedValue({ ok: false, status: 404 });
    await expect(
      fetchUrdf({ arm: "nope" }, fakeFetch as unknown as typeof fetch),
    ).rejects.toThrow("404");
  });
});

describe("catalog API", () => {
  it("posts a filter and returns robots", async () => {
    const fakeFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => [{ id: "ur3", display_name: "UR3", category: "universal_robots" }],
    });
    const result = await filterRobots(
      { category: "universal_robots" },
      fakeFetch as unknown as typeof fetch,
    );
    expect(fakeFetch).toHaveBeenCalledWith("/api/robots/filter", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ category: "universal_robots" }),
    });
    expect(result[0].id).toBe("ur3");
  });

  it("fetches categories", async () => {
    const fakeFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => [{ id: "kuka", display_name: "KUKA" }],
    });
    const cats = await fetchCategories(fakeFetch as unknown as typeof fetch);
    expect(fakeFetch).toHaveBeenCalledWith("/api/categories");
    expect(cats[0].display_name).toBe("KUKA");
  });

  it("builds an image URL", () => {
    expect(imageUrl("ur3")).toBe("/api/robots/ur3/image");
  });

  it("builds the address of a package from the parts that were chosen", () => {
    expect(packageUrl({ base: "table_mount", arm: "ur3", end_effector: undefined })).toBe(
      "/api/assembly/package?arm=ur3&base=table_mount",
    );
    expect(packageUrl({ arm: "ur3" }, "r1")).toBe("/api/assembly/package?arm=ur3&revision=r1");
    // The app turns catalog parts itself, so that the package is the full one.
    expect(packageUrl({ arm: "ur3", end_effector: "g" }, "r1", { end_effector: 90, base: 5 })).toBe(
      "/api/assembly/package?arm=ur3&end_effector=g&end_effector_turn=90&revision=r1",
    );
  });
});

describe("downloadPackage", () => {
  afterEach(() => vi.restoreAllMocks());

  const answer = (status: number, body: BodyInit, headers = {}) =>
    vi.fn(async () => new Response(body, { status, headers })) as unknown as typeof fetch;

  it("saves the file under the name that the app gives it", async () => {
    vi.useFakeTimers();
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    const saved: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      saved.push(`${this.href} ${this.download}`);
    });
    const headers = { "Content-Disposition": 'attachment; filename="ur3_bringup.zip"' };
    await downloadPackage("/x", answer(200, "zip", headers));
    expect(saved).toEqual(["blob:x ur3_bringup.zip"]);
    vi.runAllTimers();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:x");
    vi.useRealTimers();
  });

  it("takes the name of a file of the website, which has no header", async () => {
    URL.createObjectURL = vi.fn(() => "blob:x");
    const saved: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      saved.push(this.download);
    });
    await downloadPackage("./data/packages/ur3_bringup.zip", answer(200, "zip"));
    expect(saved).toEqual(["ur3_bringup.zip"]);
  });

  it("never saves an error as a package, and knows a changed model", async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click");
    const refusal = (status: number, body: string) =>
      downloadPackage("/x", answer(status, body)).catch((e) => e);
    expect(await refusal(409, '{"detail":"changed"}')).toBeInstanceOf(ModelChanged);
    const broken = await refusal(422, '{"detail":"a mesh is missing"}');
    expect(broken).not.toBeInstanceOf(ModelChanged);
    expect(broken.message).toBe("a mesh is missing");
    expect((await refusal(502, "<html>")).message).toContain("502");
    expect(click).not.toHaveBeenCalled();
  });
});


describe("a refusal of the app", () => {
  it("says the app's reason, not the address (#185)", async () => {
    const refuse = (status: number, body: unknown) =>
      vi.fn().mockResolvedValue({ ok: false, status, json: async () => body }) as unknown as typeof fetch;
    const why = async (get: typeof fetch) =>
      reason(await fetchUrdf({ arm: "a", base: "b" }, get).catch((e: unknown) => e));
    expect(await why(refuse(422, { detail: "an assembly needs an arm" }))).toBe("an assembly needs an arm");
    expect(await why(refuse(422, { detail: [{ msg: "Input should be a valid number" }] }))).toBe(
      "Input should be a valid number",
    );
    const broken = vi.fn().mockResolvedValue({
      ok: false,
      status: 502,
      json: async () => {
        throw new SyntaxError("not JSON");
      },
    }) as unknown as typeof fetch;
    expect(await why(broken)).toBe("the app answered 502");
    expect(reason(new Error("x"))).toBe("x");
    expect(reason("y")).toBe("y");
  });
});

describe("a refused filter (#212)", () => {
  it("says the reason of the app, for a page and for the whole list", async () => {
    const refuse = vi.fn(async () =>
      new Response(JSON.stringify({ detail: "payload_min must be a number" }), { status: 422 }),
    );
    await expect(filterRobots({}, refuse)).rejects.toThrow("payload_min must be a number");
    await expect(filterRobotsPage({}, 0, 10, refuse)).rejects.toThrow(
      "payload_min must be a number",
    );
  });
});
