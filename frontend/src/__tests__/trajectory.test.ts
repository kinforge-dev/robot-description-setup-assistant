import { describe, expect, it } from "vitest";
import { conditioning, defaultTarget, jacobian, PLANAR_ROWS, poseOf, positionOf, singularValues, withAxisFlipped } from "../kinematics";
import type { RobotDefinition } from "../robotDefinition";
import planar from "../samples/planar_two_link.json";
import sampleMotion from "../samples/planar_two_link.trajectory.json";
import { analyse, analysedSamples, Cancelled, readTrajectory, valuesAt, valuesOfSample, type Trajectory } from "../trajectory";
import cases from "./trajectoryCases.json";

const d = planar as unknown as RobotDefinition;
const text = JSON.stringify(sampleMotion);
const A = 0.4;
const B = 0.35;
const settings = { target: "tcp", rows: PLANAR_ROWS, characteristicLength: 0.5, threshold: 0.05 };

/** The sample's elbow turns about -z: tcp = (a cos q1 + b cos(q1 - q2), a sin q1 + b sin(q1 - q2), 0.05). */
const analytic = (q1: number, q2: number) => [A * Math.cos(q1) + B * Math.cos(q1 - q2), A * Math.sin(q1) + B * Math.sin(q1 - q2), 0.05];

function read(source = text): Trajectory {
  const r = readTrajectory(source, d);
  if (!r.ok) throw new Error(r.errors.map((e) => e.message).join("; "));
  return r.trajectory;
}

/** The same one change to the sample as cases() in rdsa/test/test_trajectory.py. */
interface Raw {
  points: { t: unknown; positions: number[] }[];
  joint_names: string[];
  units: Partial<Record<string, string>>;
  frame: string;
  interpolation: string;
}
const CHANGES: Record<string, (f: Raw) => void> = {
  repeated_timestamp: (f) => (f.points[7].t = f.points[6].t),
  text_timestamp: (f) => (f.points[3].t = "0.06s"),
  unknown_joint: (f) => (f.joint_names = ["j1", "elbow"]),
  missing_unit: (f) => delete f.units.angle,
  wrong_frame: (f) => (f.frame = "link1"),
  unknown_interpolation: (f) => (f.interpolation = "spline"),
};

describe("kinematics of the planar two-link sample", () => {
  it("places the TCP where the analytic formula does, at bookmarked poses", () => {
    for (const [q1, q2] of [[0, 0], [0.3, 0.7], [-0.4, 1.9], [0.9, -1.2]]) {
      const p = positionOf(poseOf(d, "tcp", { j1: q1, j2: q2 })!);
      analytic(q1, q2).forEach((v, k) => expect(p[k]).toBeCloseTo(v, 12));
    }
  });

  it("drops rank when stretched out and is well conditioned when bent", () => {
    const stretched = conditioning(jacobian(d, "tcp", { j1: 0.4, j2: 0 })!, PLANAR_ROWS, 0.5);
    expect(stretched.rank).toBe(1);
    expect(stretched.inverseCondition).toBeLessThan(1e-6);
    expect(stretched.nearSingular).toBe(true);
    const bent = conditioning(jacobian(d, "tcp", { j1: 0.4, j2: Math.PI / 2 })!, PLANAR_ROWS, 0.5);
    expect(bent.rank).toBe(2);
    expect(bent.nearSingular).toBe(false);
    // |det J| = a b |sin q2|, the product of the two singular values.
    expect(bent.manipulability).toBeCloseTo(A * B, 9);
    // Three task rows with two joints are never full rank.
    expect(conditioning(jacobian(d, "tcp", { j2: 1 })!, ["vx", "vy", "wz"], 0.5).inverseCondition).toBe(0);
  });

  it("finds singular values of a known matrix", () => {
    expect(singularValues([[3, 0], [0, 4]])).toEqual([4, 3]);
    const s = singularValues([[1, 1], [1, 1], [0, 0]]);
    expect(s[0]).toBeCloseTo(2, 12);
    expect(s[1]).toBeCloseTo(0, 12);
  });

  it("follows the TCP frame by default", () => expect(defaultTarget(d)).toBe("tcp"));
});

describe("trajectory files", () => {
  it("reads the sample in SI units and is exact at every sample when scrubbed back", () => {
    const tr = read();
    expect(tr.t).toHaveLength(201);
    expect(tr.recorded?.positions[0][2]).toBeCloseTo(0.05, 12); // mm in the file
    const forward = [10, 120, 50].map((i) => valuesAt(tr, tr.t[i]));
    const back = [50, 120, 10].map((i) => valuesAt(tr, tr.t[i]));
    expect(back.reverse()).toEqual(forward);
    expect(valuesAt(tr, tr.t[120])).toEqual(valuesOfSample(tr, 120));
    // Halfway between two samples: linear in joint space.
    const half = valuesAt(tr, (tr.t[120] + tr.t[121]) / 2);
    expect(half.j1).toBeCloseTo((tr.q[120][0] + tr.q[121][0]) / 2, 12);
    expect(valuesAt({ ...tr, interpolation: "hold" }, (tr.t[120] + tr.t[121]) / 2)).toEqual(valuesOfSample(tr, 120));
  });

  it("refuses the same malformed files as the Python reader, at the same sample", () => {
    for (const [name, want] of Object.entries(cases.refused)) {
      const f = JSON.parse(text);
      CHANGES[name](f);
      const r = readTrajectory(JSON.stringify(f), d);
      expect(r.ok, name).toBe(false);
      if (r.ok) continue;
      expect({ code: r.errors[0].code, sample: r.errors[0].sample ?? null }, name).toEqual(want);
    }
  });

  it("names the id of a joint given by its name, and warns of a joint left out", () => {
    const f = JSON.parse(text);
    f.joint_names = ["Shoulder", "j2"];
    const r = readTrajectory(JSON.stringify(f), d);
    expect(!r.ok && r.errors[0].message).toMatch(/its id is "j1"/);
    const one = JSON.parse(text);
    one.joint_names = ["j1"];
    one.points = one.points.map((p: { t: number; positions: number[] }) => ({ t: p.t, positions: [p.positions[0]] }));
    delete one.tcp;
    const held = readTrajectory(JSON.stringify(one), d);
    expect(held.ok && held.warnings.map((w) => w.code)).toEqual(["TRAJECTORY_JOINT_HELD"]);
  });
});

describe("checks", () => {
  it("point to the same samples as rdsa/test/test_trajectory.py", async () => {
    const a = await analyse(d, read(), settings);
    expect(a.findings.map((f) => ({ code: f.code, sample: f.sample, span: f.span, joint: f.joint ?? null }))).toEqual(cases.findings);
    for (const [sample, value] of Object.entries(cases.inverse_condition)) {
      expect(a.inverseCondition[a.samples.indexOf(Number(sample))]).toBeCloseTo(value, 6);
    }
    // The reversed elbow: from sample 51, explained by j2 alone.
    const tcp = a.findings.find((f) => f.code === "TRAJECTORY_TCP_MISMATCH")!;
    expect(tcp.message).toMatch(/j2's axis around matches/);
    // With the elbow turned the right way the recording is followed.
    const fixed = await analyse(withAxisFlipped(d, "j2"), read(), settings);
    expect(fixed.findings.map((f) => f.code)).not.toContain("TRAJECTORY_TCP_MISMATCH");
  });

  it("says what it did not check", async () => {
    const a = await analyse(d, read(), settings);
    expect(a.notChecked.join(" ")).toMatch(/Between samples nothing is checked/);
  });

  it("looks at a bounded, even spread of a long trajectory", () => {
    const { samples, stride } = analysedSamples(50_001);
    expect(stride).toBe(26);
    expect(samples[0]).toBe(0);
    expect(samples[samples.length - 1]).toBe(50_000);
  });

  it("stops when cancelled, so a stale run never reports", async () => {
    const controller = new AbortController();
    const progress: number[] = [];
    const run = analyse(d, read(), settings, controller.signal, (done) => progress.push(done));
    controller.abort();
    await expect(run).rejects.toBeInstanceOf(Cancelled);
    expect(progress.length).toBeLessThanOrEqual(1);
  });
});
