import { beforeEach, describe, expect, it, vi } from "vitest";
import type { RobotConfig, RobotFilter } from "../api";
import data from "./filterCases.json";

// As on the website.
vi.mock("../site", () => ({ HOSTED: true, BASE: "./", REPOSITORY: "" }));

const robots = data.robots as RobotConfig[];
const answer = (body: Partial<Response>) =>
  vi.fn().mockResolvedValue({ ok: true, ...body }) as unknown as typeof fetch;

let api: typeof import("../api");
beforeEach(async () => {
  vi.resetModules(); // it keeps the catalog
  api = await import("../api");
});

describe("the website without a server", () => {
  it.each(data.cases)("finds the same as the server for $filter", async (test) => {
    const found = await api.filterRobots(
      test.filter as RobotFilter,
      answer({ json: async () => robots }),
    );
    expect(found.map((r) => r.id)).toEqual(test.found);
  });

  it("loads the catalog once, and cuts it into pages", async () => {
    const get = answer({ json: async () => robots });
    const first = await api.filterRobotsPage({}, 0, 3, get);
    const second = await api.filterRobotsPage({}, 3, 3, get);
    expect(first.items.map((r) => r.id)).toEqual(["cobot", "hand", "m_10ia"]);
    expect(second.items.map((r) => r.id)).toEqual(["stand"]);
    expect(first.total).toBe(4);
    expect(get).toHaveBeenCalledTimes(1);
    expect(get).toHaveBeenCalledWith("./data/robots.json");
  });

  it("loads the catalog again after a failure", async () => {
    const broken = vi.fn().mockResolvedValue({ ok: false, status: 503 });
    await expect(
      api.filterRobots({}, broken as unknown as typeof fetch),
    ).rejects.toThrow("503");
    const found = await api.filterRobots({}, answer({ json: async () => robots }));
    expect(found).toHaveLength(4);
  });

  it("takes the model, the package and the picture from files", async () => {
    const get = answer({ text: async () => "<robot/>" });
    const ids = { base: "stand", arm: "m_10ia", end_effector: "hand" };
    const urdf = await api.fetchUrdf(ids, get);
    expect(get).toHaveBeenCalledWith("./data/models/m_10ia_hand_stand.urdf");
    expect(urdf).toEqual({ urdf_xml: "<robot/>", mesh_base: "./meshes" });
    expect(api.packageUrl(ids)).toBe("./data/models/m_10ia_hand_stand_bringup.zip");
    expect(api.packageUrl({ base: "stand" })).toBe("./data/models/stand_bringup.zip");
    expect(api.imageUrl("hand")).toBe("./data/robots/hand/image.webp");
  });
});
