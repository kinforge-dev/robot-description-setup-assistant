import { describe, expect, it } from "vitest";
import { partLinks, pythonG, turnPackage, turnUrdf, turnXacro } from "../hostedTurns";
import { unzipFiles, zipFiles } from "../zip";
import cases from "./turnCases.json";
import semanticsCases from "./semanticsCases.json";
import { differences, semantics, type Semantics } from "../semantics";

/** Written by rdsa/test/test_hosted.py from the app's own code. */
const { package: website, xacro: shapes } = cases;

type Kind = "arm" | "end_effector" | "base";

/** A zip file as Python writes it: deflated. */
async function deflatedZip(files: Record<string, string>): Promise<Uint8Array> {
  const encoder = new TextEncoder();
  const chunks: Uint8Array[] = [];
  const central: Uint8Array[] = [];
  let offset = 0;
  for (const [path, text] of Object.entries(files)) {
    const name = encoder.encode(path);
    const data = encoder.encode(text);
    const stream = new Response(data).body!.pipeThrough(new CompressionStream("deflate-raw"));
    const packed = new Uint8Array(await new Response(stream).arrayBuffer());
    const local = new DataView(new ArrayBuffer(30));
    local.setUint32(0, 0x04034b50, true);
    local.setUint16(8, 8, true);
    local.setUint32(18, packed.length, true);
    local.setUint32(22, data.length, true);
    local.setUint16(26, name.length, true);
    const entry = new DataView(new ArrayBuffer(46));
    entry.setUint32(0, 0x02014b50, true);
    entry.setUint16(10, 8, true);
    entry.setUint32(20, packed.length, true);
    entry.setUint32(24, data.length, true);
    entry.setUint16(28, name.length, true);
    entry.setUint32(42, offset, true);
    chunks.push(new Uint8Array(local.buffer), name, packed);
    central.push(new Uint8Array(entry.buffer), name);
    offset += 30 + name.length + packed.length;
  }
  const size = central.reduce((sum, b) => sum + b.length, 0);
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, central.length / 2, true);
  end.setUint16(10, central.length / 2, true);
  end.setUint32(12, size, true);
  end.setUint32(16, offset, true);
  const all = [...chunks, ...central, new Uint8Array(end.buffer)];
  const out = new Uint8Array(all.reduce((sum, b) => sum + b.length, 0));
  all.reduce((at, b) => (out.set(b, at), at + b.length), 0);
  return out;
}

/** What counts in a URDF: its links, and each joint with what it joins and how. */
function shape(urdf: string) {
  const robot = new DOMParser().parseFromString(urdf, "application/xml").documentElement;
  const of = (e: Element, tag: string, key: string) =>
    [...e.children].find((c) => c.tagName === tag)?.getAttribute(key) ?? "";
  return {
    links: [...robot.children].filter((e) => e.tagName === "link").map((e) => e.getAttribute("name")).sort(),
    joints: [...robot.children]
      .filter((e) => e.tagName === "joint")
      .map((e) => [e.getAttribute("name"), of(e, "parent", "link"), of(e, "child", "link"), of(e, "origin", "rpy"), of(e, "origin", "xyz")].join(" "))
      .sort(),
  };
}

const ids: Record<Kind, string> = { base: "stand", arm: "m_10ia", end_effector: "hand" };
const turnsOf = (
  turns: Partial<Record<Kind, number>>,
  offsets: Partial<Record<Kind, number[]>> = {},
) =>
  (["base", "arm", "end_effector"] as Kind[])
    .filter((kind) => kind in turns || kind in offsets)
    .map((kind) => ({
      id: ids[kind],
      degrees: turns[kind] ?? 0,
      links: partLinks(website.alone[kind]),
      ...(offsets[kind] && { offset: offsets[kind] }),
    }));

describe("parts turned on the website", () => {
  it("write numbers as the app does", () => {
    for (const [x, text] of [
      [Math.PI / 2, "1.5708"],
      [-Math.PI, "-3.14159"],
      [0.001 * (Math.PI / 180), "1.74533e-05"],
      [0.5, "0.5"],
      [123456789, "1.23457e+08"],
      [0.0001, "0.0001"],
    ] as const) {
      expect(pythonG(x)).toBe(text);
    }
  });

  it.each(shapes)("turn the xacro file of the app: $turns.0.id and more", (one) => {
    expect(turnXacro(one.plain, one.turns.map((t) => ({ ...t, links: new Set<string>() })), one.parents)).toBe(
      one.xacro,
    );
  });

  it.each(website.cases)("turn the package as the app would, case %#", async ({ turns, offsets, xacro, urdf }) => {
    const prefix = "m_10ia_hand_stand_bringup/";
    const zip = await deflatedZip(
      Object.fromEntries(Object.entries(website.files).map(([path, text]) => [prefix + path, text])),
    );
    const files = await turnPackage(zip, turnsOf(turns, offsets));
    const text = (path: string) => {
      const content = files[prefix + path];
      return typeof content === "string" ? content : new TextDecoder().decode(content);
    };
    expect(text("urdf/m_10ia_hand_stand.urdf.xacro")).toBe(xacro);
    expect(shape(text("urdf/m_10ia_hand_stand.urdf"))).toEqual(shape(urdf));
    // #168: the website's package holds the robot of the app's package, as Python reads it.
    const index = website.cases.findIndex((c) => c.urdf === urdf);
    const wanted = (semanticsCases.turned as unknown as Semantics[])[index];
    expect(differences(semantics(text("urdf/m_10ia_hand_stand.urdf")), wanted)).toEqual([]);
    const recipe = JSON.parse(text("assembly.json"));
    expect(recipe.revision).toBeNull();
    for (const part of recipe.parts) {
      const kind = (Object.keys(ids) as Kind[]).find((k) => ids[k] === part.id)!;
      const degrees = (turns as Partial<Record<Kind, number>>)[kind] ?? 0;
      expect(part.turn_degrees).toBeCloseTo(degrees === 180 ? -180 : degrees, 9); // as Python
      const [x, y, z, roll, pitch] = (offsets as Partial<Record<Kind, number[]>>)[kind] ?? [0, 0, 0, 0, 0];
      expect(part.offset).toEqual([x, y, z, roll === 190 ? -170 : roll, pitch]); // as Python
    }
    expect(recipe.checks.links).toBe(shape(urdf).links.length);
    expect(recipe.checks.joints).toBe(shape(urdf).joints.length);
  });

  it("show the model as the app would", () => {
    for (const { turns, offsets, urdf } of website.cases) {
      const turned = turnsOf(turns, offsets);
      expect(shape(turnUrdf(website.files["urdf/m_10ia_hand_stand.urdf"], turned).urdf)).toEqual(
        shape(urdf),
      );
    }
  });

  it("read zip files of this page and of Python, stored or deflated", async () => {
    const files = { "a/b.txt": "one", "c.txt": "two two two two" };
    const decode = (all: Record<string, Uint8Array>) =>
      Object.fromEntries(Object.entries(all).map(([k, v]) => [k, new TextDecoder().decode(v)]));
    expect(decode(await unzipFiles(await deflatedZip(files)))).toEqual(files);
    const stored = zipFiles(files);
    const bytes = await new Promise<Uint8Array>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(new Uint8Array(reader.result as ArrayBuffer));
      reader.readAsArrayBuffer(stored);
    });
    expect(decode(await unzipFiles(bytes))).toEqual(files);
  });

  it("leave a model without turns as it is", () => {
    const plain = website.files["urdf/m_10ia_hand_stand.urdf"];
    expect(shape(turnUrdf(plain, turnsOf({ arm: 360 })).urdf)).toEqual(shape(plain));
  });
});
