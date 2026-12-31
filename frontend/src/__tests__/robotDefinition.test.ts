// RobotDefinition in the browser, against the cases of rdsa/test/test_definition.py (#292).
import cases from "./definitionCases.json";
import {
  PROFILES,
  TARGET_PROFILES,
  checkDefinition,
  principalMoments,
  readiness,
  type RobotDefinition,
} from "../robotDefinition";

const codes = (found: { code: string; path?: string | null }[]) =>
  found.map((d) => [d.code, d.path ?? null]);

describe("RobotDefinition (#292)", () => {
  it("has the profiles and target mapping of Python", () => {
    expect(PROFILES).toEqual(cases.profiles);
    expect(TARGET_PROFILES).toEqual(cases.target_profiles);
  });

  it.each(cases.drafts.map((c) => [c.name, c] as const))(
    "saves the draft %s and asks what Python asks",
    (_, c) => {
      const d = c.definition as unknown as RobotDefinition;
      expect(checkDefinition(d)).toEqual([]);
      for (const [profile, expected] of Object.entries(c.readiness)) {
        expect(codes(readiness(d, profile))).toEqual(expected);
      }
    },
  );

  it.each(cases.invalid.map((c) => [c.name, c] as const))(
    "refuses %s at the same field",
    (_, c) => {
      expect(
        codes(checkDefinition(c.definition as unknown as RobotDefinition)),
      ).toEqual(c.codes);
    },
  );

  it("refuses another major version", () => {
    expect(
      codes(checkDefinition(cases.unsupported as unknown as RobotDefinition)),
    ).toEqual([["DEFINITION_UNSUPPORTED_VERSION", "version"]]);
  });

  it("asks per target as its profile", () => {
    const d = cases.drafts[0].definition as unknown as RobotDefinition;
    expect(readiness(d, "mjcf")).toEqual(readiness(d, "dynamic"));
    expect(() => readiness(d, "warp_drive")).toThrow();
  });

  it("finds principal moments of a turned tensor", () => {
    const [a, b, c] = principalMoments({
      ixx: 2,
      ixy: 1,
      ixz: 0,
      iyy: 2,
      iyz: 0,
      izz: 1,
    });
    expect(a).toBeCloseTo(1, 12);
    expect(b).toBeCloseTo(1, 12);
    expect(c).toBeCloseTo(3, 12);
  });
});
