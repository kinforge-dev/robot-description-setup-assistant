import { describe, expect, it } from "vitest";
import * as THREE from "three";
import { accept, AxisError, confirmJoint, forJoint, parseSuggestions, place, previewMatrix, segment, type AxisSuggestions } from "../axisCandidates";
import { place as placeLinks } from "../designerScene";
import type { RobotDefinition, Vector3 } from "../robotDefinition";
import cases from "./axisCases.json";

/**
 * Written by rdsa/test/test_axes.py (#309): the suggestions of the hinge, bolted, pinned and
 * sphere shapes, and what axes.preview() and axes.confirm() gave for them. The browser must give
 * the same matrices, joints and refusals.
 */
const python = cases as unknown as {
  suggestions: Record<string, AxisSuggestions>;
  previews: { set: string; candidate: string; angle: number; sign: number; matrix?: number[][]; code?: string }[];
  confirms: {
    set: string;
    candidate: string;
    answers: Record<string, unknown>;
    parent_origin: Vector3;
    joint?: Record<string, unknown>;
    code?: string;
    expected?: string[] | null;
    message?: string;
  }[];
};
const sets = Object.fromEntries(Object.entries(python.suggestions).map(([k, v]) => [k, parseSuggestions(JSON.stringify(v))]));
const codeOf = (f: () => unknown) => {
  try {
    f();
    return null;
  } catch (e) {
    if (e instanceof AxisError) return e.diagnostic;
    throw e;
  }
};

describe("axis candidates, the same as rdsa.geometry.axes", () => {
  it.each(python.previews.map((p) => [`${p.set} ${p.candidate} ${p.angle} ${p.sign}`, p] as const))("previews %s", (_, p) => {
    const c = sets[p.set].candidates.find((x) => x.id === p.candidate)!;
    if (p.code) return expect(codeOf(() => previewMatrix(c, p.angle, p.sign))?.code).toBe(p.code);
    const m = previewMatrix(c, p.angle, p.sign);
    m.forEach((row, i) => row.forEach((v, k) => expect(v).toBeCloseTo(p.matrix![i][k], 9)));
  });

  it.each(python.confirms.map((c, i) => [`${i} ${c.set} ${c.code ?? "joint"}`, c] as const))("confirms %s", (_, c) => {
    const run = () => confirmJoint(sets[c.set], c.candidate, "j", c.answers, c.parent_origin);
    if (c.code) {
      const d = codeOf(run)!;
      expect(d.code).toBe(c.code);
      expect(d.message).toBe(c.message);
      if (c.expected) expect(d.expected).toEqual(c.expected);
      return;
    }
    const j = run() as unknown as Record<string, unknown>;
    const want = c.joint!;
    expect([j.type, j.parent, j.child]).toEqual([want.type, want.parent, want.child]);
    const near = (a: number[], b: number[]) => a.forEach((v, i) => expect(v).toBeCloseTo(b[i], 9));
    near((j.origin as { translation_m: number[] }).translation_m, (want.origin as { translation_m: number[] }).translation_m);
    if (want.axis) near(j.axis as number[], want.axis as number[]);
    else expect(j.axis).toBeUndefined();
    expect(j.limit ?? null).toEqual(want.limit ? { lower: (want.limit as { lower: number }).lower, upper: (want.limit as { upper: number }).upper } : null);
    expect(j.extensions).toEqual(want.extensions);
  });

  it("refuses an id that is not among the suggestions", () => {
    const d = codeOf(() => confirmJoint(sets.hinge, "axc-0000", "j", {}));
    expect(d?.code).toBe("AXIS_CANDIDATE_STALE");
  });

  it("reads the MCP reply as well as the bare suggestions, and refuses other JSON", () => {
    expect(parseSuggestions(JSON.stringify({ suggestions: python.suggestions.hinge, preview_matrix: null })).candidates).toHaveLength(1);
    expect(codeOf(() => parseSuggestions("{}"))?.code).toBe("AXIS_INPUT_INVALID");
    expect(codeOf(() => parseSuggestions("not json"))?.code).toBe("AXIS_INPUT_INVALID");
  });

  it("draws a line through the evidence", () => {
    const c = sets.hinge.candidates[0];
    const [a, b] = segment(sets.hinge, c);
    const d = new THREE.Vector3(...b).sub(new THREE.Vector3(...a));
    expect(d.clone().normalize().dot(new THREE.Vector3(...c.direction))).toBeCloseTo(1, 12);
    expect(d.length()).toBeCloseTo(c.support_m + 0.04, 9);
  });
});

/** A bracket at the root and an arm hung from it by a joint not yet placed. */
function hingeDraft(): RobotDefinition {
  return {
    schema: "rdsa.robot-definition",
    version: "1.0",
    id: "hinge",
    kind: "arm",
    root: "bracket",
    links: [
      { id: "bracket" },
      { id: "arm", geometry: [{ role: "visual", origin: { translation_m: [0, 0, 0] } }], inertial: { mass_kg: 1, center_of_mass: { translation_m: [0.1, 0, 0] } } } as never,
      { id: "tip" },
    ],
    joints: [
      { id: "elbow", type: "fixed", parent: "bracket", child: "arm", origin: { translation_m: [0, 0, 0], rpy_rad: [0, 0, 0] } },
      { id: "wrist", type: "fixed", parent: "arm", child: "tip", origin: { translation_m: [0.2, 0, 0], rpy_rad: [0, 0, 0] } },
    ],
    frames: [{ id: "tool", role: "tcp", link: "arm", transform: { translation_m: [0.3, 0, 0] } }],
  };
}

describe("placing a joint on a candidate in the Designer", () => {
  const s = sets.hinge;
  const c = s.candidates[0];
  const answers = { joint_type: "revolute", parent: "bracket", child: "arm", sign: 1, zero_at_reference: true, lower: -1, upper: 1 };

  it("offers only the candidates between the joint's links", () => {
    expect(forJoint(s, { parent: "bracket", child: "arm" }).map((x) => x.id)).toEqual([c.id]);
    expect(forJoint(s, { parent: "arm", child: "tip" })).toEqual([]);
  });

  it("puts the joint on the axis and leaves what the child carries where it was", () => {
    const d = hingeDraft();
    const before = placeLinks(d).links;
    const next = accept(d, s, "elbow", c.id, answers);
    const j = next.joints!.find((x) => x.id === "elbow")!;
    expect(j.type).toBe("revolute");
    j.origin!.translation_m.forEach((v, i) => expect(v).toBeCloseTo(c.origin[i], 12));
    j.axis!.forEach((v, i) => expect(v).toBeCloseTo(c.direction[i], 12));
    expect(j.limit).toEqual({ lower: -1, upper: 1 });
    expect((j as { extensions?: Record<string, { candidate: string }> }).extensions?.["rdsa.axis_evidence"].candidate).toBe(c.id);
    expect(next.provenance?.["joints.elbow.origin"]).toMatchObject({ provenance: "derived", source: `axis-suggestions:${c.id}` });
    // The tip, the tool frame and the arm's centre of mass are where they were in the root frame.
    const after = placeLinks(next).links;
    const world = (m: THREE.Matrix4, p: Vector3) => new THREE.Vector3(...p).applyMatrix4(m);
    const tip = world(after.get("tip")!, [0, 0, 0]);
    tip.toArray().forEach((v, i) => expect(v).toBeCloseTo(world(before.get("tip")!, [0, 0, 0]).getComponent(i), 12));
    const com = (x: RobotDefinition) => world(placeLinks(x).links.get("arm")!, (x.links![1].inertial!.center_of_mass!.translation_m) as Vector3);
    com(next).toArray().forEach((v, i) => expect(v).toBeCloseTo(com(d).getComponent(i), 12));
    const tool = (x: RobotDefinition) => world(placeLinks(x).links.get("arm")!, x.frames![0].transform!.translation_m);
    tool(next).toArray().forEach((v, i) => expect(v).toBeCloseTo(tool(d).getComponent(i), 12));
    expect(d).toEqual(hingeDraft()); // nothing changed in place
  });

  it("turns the child about the candidate's axis at a test angle, and the flip turns it back", () => {
    const d = hingeDraft();
    const trial = place(d, "elbow", c, 1, "revolute");
    const flipped = place(d, "elbow", c, -1, "revolute");
    const tip = (x: RobotDefinition, v: number) => new THREE.Vector3().applyMatrix4(placeLinks(x, { elbow: v }).links.get("tip")!);
    const m = previewMatrix(c, 0.7, 1);
    const p0 = tip(d, 0);
    const expected = [0, 1, 2].map((i) => m[i][0] * p0.x + m[i][1] * p0.y + m[i][2] * p0.z + m[i][3]);
    tip(trial, 0.7).toArray().forEach((v, i) => expect(v).toBeCloseTo(expected[i], 12));
    tip(flipped, -0.7).toArray().forEach((v, i) => expect(v).toBeCloseTo(expected[i], 12));
  });

  it("keeps the joint as it was when the engineer's answers are missing", () => {
    const d = hingeDraft();
    expect(codeOf(() => accept(d, s, "elbow", c.id, { ...answers, zero_at_reference: null }))?.code).toBe("AXIS_CONFIRMATION_INCOMPLETE");
    expect(codeOf(() => accept(d, sets.bolted, "elbow", sets.bolted.candidates[0].id, answers))?.code).toBe("AXIS_CONFIRMATION_INVALID");
    expect(d).toEqual(hingeDraft());
  });
});
