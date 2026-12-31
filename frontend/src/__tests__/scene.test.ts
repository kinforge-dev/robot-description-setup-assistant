import { describe, expect, it } from "vitest";
import { cellUrdf } from "../cellUrdf";
import {
  capabilities,
  compose,
  duplicate,
  errorsOf,
  IDENTITY,
  inventory,
  rpyMatrix,
  validateScene,
  worldPoses,
  type Pose,
  type Scene,
} from "../scene";
import cases from "./sceneCases.json";

const close = (a: number[], b: number[], tol = 1e-9) =>
  a.length === b.length && a.every((v, i) => Math.abs(v - b[i]) <= tol);

/** A link's pose at zero joints, from the joints' origins: enough to compare two writers. */
function zeroPose(urdf: string, link: string): Pose {
  const doc = new DOMParser().parseFromString(urdf, "application/xml");
  const byChild = new Map<string, Element>();
  for (const joint of doc.querySelectorAll("robot > joint")) {
    byChild.set(joint.querySelector("child")!.getAttribute("link")!, joint);
  }
  const chain: Element[] = [];
  for (let here = link; byChild.has(here); ) {
    const joint = byChild.get(here)!;
    chain.unshift(joint);
    here = joint.querySelector("parent")!.getAttribute("link")!;
  }
  let pose: Pose = [IDENTITY, [0, 0, 0]];
  for (const joint of chain) {
    const origin = joint.querySelector("origin");
    const xyz = (origin?.getAttribute("xyz") ?? "0 0 0").split(" ").map(Number);
    const rpy = (origin?.getAttribute("rpy") ?? "0 0 0").split(" ").map(Number);
    pose = compose(pose, [rpyMatrix(rpy[0], rpy[1], rpy[2]), xyz as [number, number, number]]);
  }
  return pose;
}

describe("scenes as Python composes them", () => {
  for (const c of cases.cases) {
    it(`${c.name}: frames, links, tool poses and targets`, () => {
      const scene = c.scene as unknown as Scene;
      expect(errorsOf(validateScene(scene))).toEqual([]);
      const frames = inventory(scene);
      expect(frames.map((f) => f.name)).toEqual(c.frames.map((f) => f.name));
      frames.forEach((f, i) => {
        const want = c.frames[i];
        expect([f.parent, f.source, f.kind]).toEqual([want.parent, want.source, want.kind]);
        expect(close(f.xyz, want.xyz)).toBe(true);
        expect(close(f.quaternion_xyzw, want.quaternion_xyzw)).toBe(true);
      });
      const cell = cellUrdf(scene, c.robots as unknown as Record<string, string>);
      expect(cell.diagnostics).toEqual([]);
      const doc = new DOMParser().parseFromString(cell.urdf, "application/xml");
      const links = [...doc.querySelectorAll("robot > link")].map((l) => l.getAttribute("name")).sort();
      expect(links).toEqual(c.links);
      for (const [link, xyz] of Object.entries(c.tool_poses)) {
        expect(close(zeroPose(cell.urdf, link)[1], xyz as number[])).toBe(true);
      }
      expect(cell.omitted).toEqual(c.omitted);
      expect(capabilities(scene)).toEqual(c.capabilities);
    });
  }

  for (const r of cases.refused) {
    it(`refuses ${r.expect}`, () => {
      const found = validateScene(r.scene);
      expect(found.map((d) => d.code)).toEqual(r.codes);
    });
  }

  it("duplicates a station as Python does", () => {
    const d = cases.duplicate;
    const scene = d.scene as unknown as Scene;
    const station = scene.entities.find((e) => e.id === d.group)!;
    const result = duplicate(scene, d.group, d.new, {
      ...station.transform,
      translation_m: [0, 3, 0],
    });
    expect(result).toEqual(d.result);
    expect(errorsOf(validateScene(result))).toEqual([]);
  });

  it("moves a station's children once and leaves the other station", () => {
    const d = cases.duplicate;
    const scene = d.result as unknown as Scene;
    const before = worldPoses(scene);
    const conveyor = scene.entities.find((e) => e.id === "station_b_conveyor")!;
    const moved: Scene = {
      ...scene,
      entities: scene.entities.map((e) =>
        e === conveyor
          ? { ...e, transform: { ...e.transform, translation_m: [1.25, 0, 0] as [number, number, number] } }
          : e,
      ),
    };
    const after = worldPoses(moved);
    for (const name of ["station_b_camera", "station_b_pick"]) {
      expect(after.get(name)![1][0]).toBeCloseTo(before.get(name)![1][0] + 0.25, 12);
    }
    for (const name of ["station_a_conveyor", "station_a_camera", "station_a_pick"]) {
      expect(after.get(name)).toEqual(before.get(name));
    }
  });

  it("finds a missing private mesh", () => {
    const scene = structuredClone(cases.cases[0].scene) as unknown as Scene;
    const table = scene.entities.find((e) => e.id === "table")!;
    if (table.kind !== "fixture") throw new Error("table");
    delete table.shape;
    table.frames = {};
    table.mesh = { file: "table.stl", sha256: "a".repeat(64), scale_to_m: 0.001 };
    for (const e of scene.entities) if (e.parent?.entity === "table") e.parent.frame = "origin";
    expect(errorsOf(validateScene(scene))).toEqual([]);
    const missing = validateScene(scene, new Set());
    expect(missing.map((d) => [d.code, d.entity])).toEqual([["SCENE_FIXTURE_MISSING", "table"]]);
  });
});
