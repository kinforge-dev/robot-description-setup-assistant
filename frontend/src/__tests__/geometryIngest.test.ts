import { describe, expect, it } from "vitest";
import { meshBox, readMesh } from "../customMesh";
import { chooseUnit, meshFacts, meshWarnings } from "../geometryIngest";
import shared from "./geometryCases.json";

interface Case {
  file: string;
  unit: string | null;
  codes: string[];
  metres_per_unit: number | null;
  export_scale: number | null;
  bounds_m: [number[], number[]] | null;
  references: string[];
}

const files = shared.files as Record<string, string>;

// The same files and units as rdsa/test/test_geometry.py, so that the browser and Python agree.
describe("geometry ingestion matches rdsa.geometry (#293)", () => {
  it.each(shared.cases as Case[])("$file with unit $unit", async (c) => {
    const text = files[c.file];
    const facts = meshFacts(c.file, text);
    expect(facts.references.map((r) => r.target)).toEqual(c.references);
    const choice = chooseUnit(facts, c.unit);
    expect(choice.questions.map((q) => q.code).sort()).toEqual(c.codes);
    expect(choice.metresPerUnit).toBe(c.metres_per_unit);
    expect(choice.exportScale).toBe(c.export_scale);
    if (!c.bounds_m) return;
    // As the 3D view shows it: the URDF scale on a group, the mesh with its own COLLADA scale.
    const object = await readMesh(c.file, new Blob([text]));
    const box = meshBox(object, choice.exportScale!, [0, 0, 0]);
    box.min
      .toArray()
      .forEach((v, i) => expect(v).toBeCloseTo(c.bounds_m![0][i], 6));
    box.max
      .toArray()
      .forEach((v, i) => expect(v).toBeCloseTo(c.bounds_m![1][i], 6));
  });

  it("names a missing material library, an external texture and a turned up axis", () => {
    const obj = meshFacts("a.obj", "mtllib a.mtl\nv 0 0 0\n");
    expect(meshWarnings(obj, new Set(["a.obj"])).map((w) => w.code)).toEqual([
      "MESH_REFERENCE_MISSING",
    ]);
    expect(meshWarnings(obj, new Set(["a.obj", "a.mtl"]))).toEqual([]);
    const dae = meshFacts(
      "a.dae",
      "<COLLADA><asset><up_axis>Y_UP</up_axis></asset><library_images><image><init_from>http://x/t.png</init_from></image></library_images></COLLADA>",
    );
    expect(meshWarnings(dae, new Set()).map((w) => w.code)).toEqual([
      "MESH_UP_AXIS_UNCONFIRMED",
      "MESH_EXTERNAL_REFERENCE",
    ]);
    expect(() =>
      meshFacts(
        "a.dae",
        '<COLLADA><asset><unit meter="-1"/></asset></COLLADA>',
      ),
    ).toThrow(/positive/);
    expect(
      chooseUnit(meshFacts("a.stl", ""), "furlong").questions.map(
        (q) => q.code,
      ),
    ).toEqual(["MESH_UNIT_UNKNOWN"]);
    expect(() => meshFacts("a.ply", "")).toThrow(/only STL, DAE and OBJ/);
  });
});
