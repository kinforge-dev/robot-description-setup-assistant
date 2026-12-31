// Physical properties and gripper behaviour in the Robot Designer (#303).
import * as THREE from "three";
import cases from "./gripperCases.json";
import { setField } from "../designerModel";
import { aperture, checkInertia, checkPhysical, inertialPose, keepPrior, overridesOf, principal, revertOverride } from "../physical";
import type { Link, RobotDefinition } from "../robotDefinition";

const box = (m: number, [a, b, c]: number[]) => ({
  ixx: (m / 12) * (b * b + c * c),
  ixy: 0,
  ixz: 0,
  iyy: (m / 12) * (a * a + c * c),
  iyz: 0,
  izz: (m / 12) * (a * a + b * b),
});

/** A link at 0.1 m up its parent, with an asymmetric box of 2 kg whose COM is moved and turned. */
const arm = (inertial: Link["inertial"]): RobotDefinition =>
  ({
    schema: "rdsa.robot-definition",
    version: "1.0",
    id: "cell",
    kind: "arm",
    root: "base",
    links: [{ id: "base" }, { id: "body", inertial }],
    joints: [{ id: "j", type: "fixed", parent: "base", child: "body", origin: { translation_m: [0, 0, 0.1], rpy_rad: [0, 0, 0] } }],
  }) as unknown as RobotDefinition;

const turned = { translation_m: [0.05, 0.02, 0], rpy_rad: [0, 0, Math.PI / 4] };

describe("inertia (#303)", () => {
  it("finds the principal moments and axes of a turned tensor", () => {
    // diag(1, 2, 3) turned 30 degrees about z.
    const r = new THREE.Matrix3().setFromMatrix4(new THREE.Matrix4().makeRotationZ(Math.PI / 6));
    const d = new THREE.Matrix3().set(1, 0, 0, 0, 2, 0, 0, 0, 3);
    const t = r.clone().multiply(d).multiply(r.clone().transpose()).elements;
    const p = principal({ ixx: t[0], ixy: t[3], ixz: t[6], iyy: t[4], iyz: t[7], izz: t[8] });
    expect([...p.moments].sort()).toEqual([expect.closeTo(1, 12), expect.closeTo(2, 12), expect.closeTo(3, 12)]);
    expect(p.axes.determinant()).toBeCloseTo(1, 12);
    const i = p.moments.findIndex((m) => Math.abs(m - 1) < 1e-9);
    const axis = new THREE.Vector3().setFromMatrix3Column(p.axes, i);
    expect(Math.abs(axis.dot(new THREE.Vector3(Math.cos(Math.PI / 6), Math.sin(Math.PI / 6), 0)))).toBeCloseTo(1, 12);
  });

  it("places a translated and turned centre of mass in the link frame", () => {
    const d = arm({ mass_kg: 2, center_of_mass: turned as never, inertia: box(2, [0.1, 0.2, 0.3]) });
    const pose = inertialPose(d, "body")!;
    const at = new THREE.Vector3().setFromMatrixPosition(pose);
    expect(at.toArray()).toEqual([expect.closeTo(0.05, 12), expect.closeTo(0.02, 12), expect.closeTo(0.1, 12)]);
    const x = new THREE.Vector3(1, 0, 0).transformDirection(pose);
    expect(x.toArray()).toEqual([expect.closeTo(Math.SQRT1_2, 12), expect.closeTo(Math.SQRT1_2, 12), expect.closeTo(0, 12)]);
  });

  it("draws the equivalent ellipsoid of an asymmetric box in its proportions", () => {
    const d = arm({ mass_kg: 2, center_of_mass: turned as never, inertia: box(2, [0.1, 0.2, 0.3]) });
    const check = checkInertia(d.links![1], 1);
    expect(check.diagnostics).toEqual([]);
    const k = Math.sqrt(5 / 12);
    expect(check.ellipsoid).toEqual([expect.closeTo(0.1 * k, 12), expect.closeTo(0.2 * k, 12), expect.closeTo(0.3 * k, 12)]);
  });

  it("gives a diagnostic and no ellipsoid for moments no body has", () => {
    const bad = (inertia: ReturnType<typeof box>) => checkInertia(arm({ mass_kg: 1, inertia }).links![1], 1);
    const triangle = bad({ ixx: 1, ixy: 0, ixz: 0, iyy: 1, iyz: 0, izz: 3 });
    expect(triangle.diagnostics.map((x) => x.code)).toEqual(["DESIGNER_INERTIA_TRIANGLE"]);
    expect(triangle.ellipsoid).toBeNull();
    const negative = bad({ ixx: 1, ixy: 2, ixz: 0, iyy: 1, iyz: 0, izz: 1 });
    expect(negative.diagnostics.map((x) => [x.code, x.path])).toEqual([["DESIGNER_INERTIA_NOT_POSITIVE", "links[1].inertial.inertia"]]);
    expect(negative.ellipsoid).toBeNull();
  });

  it("keeps a measured zero mass apart from an unknown one", () => {
    const zero = { ixx: 0, ixy: 0, ixz: 0, iyy: 0, iyz: 0, izz: 0 };
    expect(checkPhysical(arm({ mass_kg: 0 }))).toEqual([]);
    expect(checkPhysical(arm(undefined))).toEqual([]);
    expect(checkPhysical(arm({ mass_kg: 0, inertia: { ...zero, ixx: 1 } })).map((x) => x.code)).toContain("DESIGNER_MASSLESS_WITH_INERTIA");
    expect(checkPhysical(arm({ mass_kg: 2 })).map((x) => [x.code, x.severity])).toEqual([["DESIGNER_MASS_WITHOUT_INERTIA", "warning"]]);
  });
});

describe("a sourced value a user replaces (#303)", () => {
  it("keeps the first source beside the override and puts it back without loss", () => {
    const base = arm({ mass_kg: 1.2 });
    base.sources = [{ id: "sheet", kind: "datasheet", ref: "p. 4" }] as never;
    base.provenance = { "links.body.inertial.mass_kg": { provenance: "sourced", source: "source:sheet" } };
    const write = (d: RobotDefinition, v: unknown) => setField(d, "body", "inertial.mass_kg", v);
    const once = keepPrior(base, write(base, 1.35), "links.body.inertial.mass_kg", 1.2);
    expect(once.provenance!["links.body.inertial.mass_kg"]).toEqual({ provenance: "user" });
    expect(overridesOf(once)["links.body.inertial.mass_kg"]).toMatchObject({ value: 1.2, trace: { provenance: "sourced", source: "source:sheet" } });
    // A second edit keeps the first source as the one to go back to.
    const twice = keepPrior(once, write(once, 1.4), "links.body.inertial.mass_kg", 1.35);
    expect(overridesOf(twice)["links.body.inertial.mass_kg"].value).toBe(1.2);
    const back = revertOverride(twice, "links.body.inertial.mass_kg", write);
    expect(back.links![1].inertial!.mass_kg).toBe(1.2);
    expect(back.provenance!["links.body.inertial.mass_kg"]).toEqual({ provenance: "sourced", source: "source:sheet" });
    expect(JSON.stringify(back)).toBe(JSON.stringify(base));
  });
});

describe("gripper aperture (#303)", () => {
  const jaws = cases.grippers.find((c) => c.name === "jaws_85")!.definition as unknown as RobotDefinition;

  it.each([
    [0, "closed"],
    [0.0425, null],
    [0.085, "open"],
  ] as const)("opens the symmetric hand to %s m pad to pad", (command, saturated) => {
    const a = aperture(jaws, command);
    expect(a.diagnostics).toEqual([]);
    expect(a.padDistance).toBeCloseTo(command, 12);
    expect(a.saturated).toBe(saturated);
    expect(a.values.finger_left_joint).toBeCloseTo(command / 2, 12);
    expect(a.values.finger_right_joint).toBeCloseTo(command / 2, 12);
  });

  it("refuses a command outside the range with the joint", () => {
    expect(aperture(jaws, 0.095).diagnostics.map((x) => [x.code, x.entity])).toEqual([["GRIPPER_COMMAND_OUT_OF_RANGE", "finger_left_joint"]]);
  });

  it("finds jaws that close as the command opens", () => {
    // Opposed jaws 20 mm apart when closed, with both finger axes the wrong way round.
    const opposed = JSON.parse(JSON.stringify(jaws)) as RobotDefinition & { end_effector: { command: { closed: number } } };
    opposed.end_effector.command.closed = 0.02;
    opposed.frames!.find((f) => f.id === "pad_left")!.transform = { translation_m: [0, 0.01, 0], rpy_rad: [0, 0, 0] };
    opposed.frames!.find((f) => f.id === "pad_right")!.transform = { translation_m: [0, 0.01, 0], rpy_rad: [0, 0, Math.PI] };
    // The right pad is turned half a turn, so it sits at -0.01 m on its finger.
    const right = opposed.frames!.find((f) => f.id === "pad_right")!;
    right.transform = { translation_m: [0, -0.01, 0], rpy_rad: [0, 0, Math.PI] };
    expect(aperture(opposed, 0.085).padDistance).toBeCloseTo(0.085, 12);
    expect(aperture(opposed, 0.085).diagnostics).toEqual([]);
    for (const j of opposed.joints!) j.axis = j.axis!.map((v) => -v) as never;
    const inverted = aperture(opposed, 0.085);
    expect(inverted.diagnostics.map((x) => x.code)).toEqual(["DESIGNER_JAWS_INVERTED"]);
  });

  it("says so when the pads do not match the command", () => {
    const wrong = JSON.parse(JSON.stringify(jaws)) as RobotDefinition & { end_effector: { command: { per_finger: number } } };
    wrong.end_effector.command.per_finger = 1;
    const a = aperture(wrong, 0.04);
    expect(a.diagnostics.map((x) => x.code)).toEqual(["DESIGNER_APERTURE_MISMATCH"]);
    expect(a.padDistance).toBeCloseTo(0.08, 12);
  });
});
