// The problem report holds nothing a customer would not want to share (#332).
import { describe, expect, it } from "vitest";
import { FIELDS, issueReport } from "../issueReport";
import type { RobotDefinition } from "../robotDefinition";
import jaws from "../samples/jaws_85.json";

const secret = JSON.parse(
  JSON.stringify(jaws)
    .split("finger_left").join("acme_secret_finger")
    .split("Gripper datasheet, page 3").join("ACME confidential drawing 4711")
    .split("meshes/finger_pad.stl").join("customers/acme/pad_rev7.stl"),
) as RobotDefinition & { notes?: string };
secret.notes = "Prototype for ACME line 3";
// The schema is outside frontend/, which the Docker build type-checks alone: read through Vite.
const schemas = import.meta.glob("../../../schemas/robot-definition-1.schema.json", { eager: true, import: "default" });

describe("problem report", () => {
  it("says where a problem is by kind and place, never by id, name, source or file", () => {
    const report = issueReport({
      definition: secret,
      diagnostics: [
        { code: "DEFINITION_MISSING_LIMIT", level: "question", path: "joints.acme_secret_finger_joint.limit.effort" },
        { code: "DESIGNER_PAD_UNPLACED", level: "advisory", path: "acme_secret_finger/links/acme_secret_finger/geometry/pad_mesh" },
        { code: "X", level: "advisory", path: "links.UNKNOWN_Thing.inertial.mass_kg" },
      ],
      app: { version: "1.0.0", mode: "hosted", view: "designer" },
      note: "  slider jumps  ",
    });
    const text = JSON.stringify(report);
    for (const leak of ["acme", "ACME", "4711", "pad_rev7", "customers/", "Prototype", "Parallel jaws", "jaws_demo", "Left finger", "UNKNOWN_Thing"])
      expect(text).not.toContain(leak);
    expect(report.diagnostics.map((d) => d.where)).toEqual([
      "joints.joint#1.limit.effort",
      "link#2/links/link#2/geometry/…",
      "links.….inertial.mass_kg",
    ]);
    expect(report.component).toMatchObject({ kind: "end_effector", links: 3, joints: { prismatic: 2 }, mesh_formats: { stl: 1 } });
    expect(report.note).toBe("slider jumps");
  });

  it("keeps exactly the field names of the RobotDefinition schema", () => {
    const schema = Object.values(schemas)[0];
    expect(schema).toBeDefined();
    const names = new Set<string>();
    const walk = (o: unknown): void => {
      if (Array.isArray(o)) o.forEach(walk);
      else if (o && typeof o === "object") {
        const props = (o as { properties?: unknown }).properties;
        if (props && typeof props === "object" && !Array.isArray(props)) Object.keys(props).forEach((k) => names.add(k));
        Object.values(o).forEach(walk);
      }
    };
    walk(schema);
    expect([...FIELDS].sort()).toEqual([...names].sort());
  });
});
