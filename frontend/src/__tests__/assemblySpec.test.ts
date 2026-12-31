// AssemblySpec and assembly.json v1 in the browser, against the cases of rdsa/test/test_spec.py.
import cases from "./specCases.json";
import {
  importManifestV1,
  quaternion,
  rotationAngle,
  rpy,
  transformFromV1,
  v1FromTransform,
  validateSpec,
} from "../assemblySpec";

/** Python writes an empty "frames" and "outputs"; they say nothing. */
function plain(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(plain);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value)
        .filter(
          ([, v]) =>
            !(
              v &&
              typeof v === "object" &&
              !Array.isArray(v) &&
              !Object.keys(v).length
            ),
        )
        .filter(([k, v]) => !(k === "outputs" && Array.isArray(v) && !v.length))
        .map(([k, v]) => [k, plain(v)]),
    );
  }
  return value;
}

describe("AssemblySpec (#234)", () => {
  it("makes 100 mm and 90 degrees 0.1 m and pi/2, once", () => {
    const t = transformFromV1(90, [100, 0, 0, 0, 0]);
    expect(t.translation_m).toEqual([0.1, 0, 0]);
    expect(t.rpy_rad).toEqual([0, 0, Math.PI / 2]);
    expect(v1FromTransform(t)).toEqual([90, [100, 0, 0, 0, 0]]);
  });

  it.each(cases.mappings)(
    "maps $turn_degrees and $offset as Python does",
    (m) => {
      const t = transformFromV1(m.turn_degrees, m.offset);
      expect(t.translation_m).toEqual(m.translation_m); // to the last bit
      expect(t.rpy_rad).toEqual(m.rpy_rad);
      const [turn, offset] = v1FromTransform(t);
      expect(turn).toBeCloseTo(m.back[0] as number, 9);
      (m.back[1] as number[]).forEach((v, i) =>
        expect(offset[i]).toBeCloseTo(v, 9),
      );
    },
  );

  it.each([
    [0, Math.PI / 2, 0],
    [Math.PI / 2, Math.PI / 2, 0],
    [0.4, -Math.PI / 2, -1.1],
    [-2, Math.PI / 2, 2.5],
  ])(
    "keeps roll and yaw at a pitch of a quarter turn (%f, %f, %f)",
    (r, p, y) => {
      const q = quaternion([r, p, y]);
      const back = rpy(q);
      expect(back[1]).toBeCloseTo(p, 12);
      expect(rotationAngle(quaternion(back), q)).toBeLessThan(1e-9);
    },
  );

  it("takes a quaternion as the same rotation as its rpy", () => {
    const r = [0.3, -1.1, 2.5];
    const q = quaternion(r);
    rpy(q).forEach((v, i) => expect(v).toBeCloseTo(r[i], 12));
    expect(
      rotationAngle(
        q,
        q.map((v) => -v),
      ),
    ).toBe(0);
  });

  it("accepts the request", () => {
    expect(validateSpec(cases.request)).toEqual([]);
  });

  it.each(cases.invalid)(
    "refuses $name with the same code and path",
    ({ spec, codes }) => {
      const found = validateSpec(spec);
      // Python checks the catalog too; the browser checks the structure. Both give these.
      expect(found.map((d) => [d.code, d.path])).toEqual(codes);
      found.forEach((d) => expect(d.next_action).toBeTruthy());
    },
  );

  it("refuses a number that is not finite", () => {
    const spec = structuredClone(cases.request) as {
      instances: { transform: { translation_m: number[] } }[];
    };
    spec.instances[1].transform.translation_m[0] = NaN;
    expect(validateSpec(spec).map((d) => [d.code, d.path])).toEqual([
      ["SPEC_NOT_FINITE", "instances[1].transform.translation_m[0]"],
    ]);
  });

  it.each(cases.manifests)("imports the $name manifest as Python does", (c) => {
    const result = importManifestV1(c.manifest);
    expect(result.status).toBe(c.status);
    expect(result.model_revision).toBe(c.model_revision);
    expect(result.missing.map((d) => [d.code, d.path])).toEqual(c.missing);
    expect(result.notes.map((d) => [d.code, d.path])).toEqual(c.notes);
    expect(plain(result.spec)).toEqual(plain(c.spec));
    expect(result.source_record).toEqual(c.manifest);
  });
});
