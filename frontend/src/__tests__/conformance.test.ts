// The conformance cases of #476 in the browser: the TypeScript the website and the offline
// Designer run answers the same engineering questions as RDSA's Python, MCP and CLI. The cases
// come from rdsa/test/fixtures/conformance/cases-1.json; rdsa/test/test_conformance.py writes
// conformanceCases.json from it (RDSA_WRITE_CASES=1). Nothing here reaches a server or the
// network: every way to send something fails, and none is used.
import * as THREE from "three";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RobotConfig, RobotFilter } from "../api";
import { rpy, validateSpec } from "../assemblySpec";
import { applyEdits, ExchangeError, questionsOf, type DraftEdit } from "../draftExchange";
import { matrixOf, place } from "../designerScene";
import type { RobotDefinition } from "../robotDefinition";
import data from "./conformanceCases.json";

vi.mock("../site", () => ({ HOSTED: true, BASE: "./", REPOSITORY: "" }));

interface Case {
  id: string;
  kind: "filter" | "spec" | "questions" | "edit" | "poses";
  outcome: string;
  robots?: RobotConfig[];
  filter?: RobotFilter;
  spec?: unknown;
  definition?: RobotDefinition;
  component?: string;
  profile?: string;
  edits?: DraftEdit[];
  frames?: Record<string, string>;
  facts?: Record<string, unknown>;
  diagnostics?: Record<string, unknown>[];
}

type Observed = { outcome: string; facts?: Record<string, unknown>; diagnostics?: Record<string, unknown>[] };

const TOLERANCE = 1e-9;

/** Every place where got differs from want, as Python's conformance.differences says it. */
export function differences(want: unknown, got: unknown, path = ""): string[] {
  if (Array.isArray(want) && Array.isArray(got)) {
    if (want.length !== got.length) return [`${path}: expected ${want.length} items ${JSON.stringify(want)}, observed ${got.length} ${JSON.stringify(got)}`];
    return want.flatMap((w, i) => differences(w, got[i], `${path}[${i}]`));
  }
  if (want && got && typeof want === "object" && typeof got === "object") {
    const keys = [...new Set([...Object.keys(want), ...Object.keys(got)])].sort();
    return keys.flatMap((k) => {
      const w = (want as Record<string, unknown>)[k];
      const g = (got as Record<string, unknown>)[k];
      if (!(k in got)) return [`${path}/${k}: expected ${JSON.stringify(w)}, observed nothing`];
      if (!(k in want)) return [`${path}/${k}: not expected, observed ${JSON.stringify(g)}`];
      return differences(w, g, `${path}/${k}`);
    });
  }
  if (typeof want === "number" && typeof got === "number") {
    if (Math.abs(want - got) <= TOLERANCE * Math.max(1, Math.abs(want))) return [];
  } else if (want === got) return [];
  return [`${path || "/"}: expected ${JSON.stringify(want)}, observed ${JSON.stringify(got)}`];
}

const tidy = (v: number) => (Math.abs(v) < 1e-15 ? 0 : v);

/** The world pose of a frame of the definition, mounted at the origin: as resolve_assembly. */
function pose(d: RobotDefinition, frameId: string) {
  const frame = d.frames?.find((f) => f.id === frameId);
  const link = frame && place(d).links.get(frame.link);
  if (!frame || !link) return null;
  const m = link.clone().multiply(matrixOf(frame.transform));
  const position = new THREE.Vector3();
  const turn = new THREE.Quaternion();
  m.decompose(position, turn, new THREE.Vector3());
  return { xyz_m: position.toArray().map(tidy), rpy_rad: rpy([turn.x, turn.y, turn.z, turn.w]).map(tidy) };
}

/** What the browser answers to one case, in the shape the case expects. */
export async function observe(c: Case): Promise<Observed> {
  if (c.kind === "filter") {
    const { matches } = await import("../hosted");
    const found = c.robots!.filter((r) => matches(r, c.filter!));
    return {
      outcome: "ok",
      facts: { "result.total": found.length, "result.items[].id": found.map((r) => r.id), "result.items[].rated_payload_kg": found.map((r) => r.specifications.payload_kg) },
    };
  }
  if (c.kind === "spec") {
    const found = validateSpec(c.spec);
    const keys = Object.keys(c.diagnostics![0] ?? { code: 0 });
    return { outcome: found.length ? "bad_input" : "ok", diagnostics: found.map((d) => Object.fromEntries(keys.map((k) => [k, (d as unknown as Record<string, unknown>)[k] ?? null]))) };
  }
  if (c.kind === "questions") {
    const found = questionsOf(c.component!, c.definition!, c.profile!);
    return { outcome: found.length ? "needs_input" : "ok", diagnostics: found.map((q) => ({ code: q.code, path: q.path })) };
  }
  if (c.kind === "edit") {
    try {
      applyEdits(c.component!, c.definition!, c.edits!);
      return { outcome: "ok", diagnostics: [] };
    } catch (e) {
      if (!(e instanceof ExchangeError)) throw e;
      return { outcome: "bad_input", diagnostics: [{ code: e.diagnostic.code }] };
    }
  }
  const facts: Record<string, unknown> = {};
  for (const [name, id] of Object.entries(c.frames!)) {
    const found = pose(c.definition!, id);
    facts[`result.frames[name=${name}].xyz_m`] = found?.xyz_m ?? null;
    facts[`result.frames[name=${name}].rpy_rad`] = found?.rpy_rad ?? null;
  }
  return { outcome: "ok", facts };
}

export function expected(c: Case): Observed {
  return { outcome: c.outcome, ...(c.facts ? { facts: c.facts } : {}), ...(c.diagnostics ? { diagnostics: c.diagnostics } : {}) };
}

const cases = data.cases as unknown as Case[];
let sent: string[] = [];

beforeEach(() => {
  sent = [];
  vi.stubGlobal("fetch", vi.fn((url: unknown) => (sent.push(`fetch ${String(url)}`), Promise.reject(new Error("offline")))));
  vi.stubGlobal("WebSocket", vi.fn((url: unknown) => sent.push(`ws ${String(url)}`)));
});
afterEach(() => vi.unstubAllGlobals());

describe("the conformance cases of #476 in the browser", () => {
  it("are the ones of fixtures/conformance/cases-1.json", () => {
    expect(data.schema).toBe("rdsa.conformance-browser-cases");
    expect(data.version).toMatch(/^1\./);
    expect(cases.map((c) => c.kind).sort()).toEqual(expect.arrayContaining(["edit", "filter", "poses", "questions", "spec"]));
  });

  it.each(cases.map((c) => [c.id, c] as const))("%s answers as the case expects, offline", async (_id, c) => {
    const found = differences(expected(c), await observe(c));
    expect(found.map((d) => `${c.id} through browser differs from cases-1.json: ${d}`)).toEqual([]);
    expect(sent).toEqual([]);
  });

  it("fails a seeded mistake with the interface and the field: metres read as millimetres", async () => {
    const c = cases.find((x) => x.id === "millimetres_to_metres")!;
    const seen = await observe(c);
    const key = "result.frames[name=arm.tcp].xyz_m";
    const wrong = { ...seen, facts: { ...seen.facts, [key]: (seen.facts![key] as number[]).map((v) => v * 1000) } };
    expect(differences(expected(c), wrong)).toEqual([`/facts/${key}[0]: expected 0.2, observed 200`, `/facts/${key}[1]: expected 0.03, observed 30`, `/facts/${key}[2]: expected 0.15, observed 150.00000000000003`]);
  });

  it("fails a missing diagnostic and an invalid success", async () => {
    const c = cases.find((x) => x.id === "incomplete_mass")!;
    const seen = await observe(c);
    expect(differences(expected(c), { ...seen, diagnostics: seen.diagnostics!.slice(1) })[0]).toMatch(/^\/diagnostics: expected 4 items/);
    expect(differences(expected(c), { ...seen, outcome: "ok" })).toEqual(['/outcome: expected "needs_input", observed "ok"']);
  });
});
