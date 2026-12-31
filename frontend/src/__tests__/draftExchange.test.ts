// A draft handed between an agent and the Robot Designer as files (#304). The agent's side is
// rdsa/test/test_exchange.py: it writes exchangeCases.json (the draft's ZIP) and applies the change
// file this test writes (exchangeChange.json, with RDSA_WRITE_CASES=1) in a fresh MCP process.
import cases from "./exchangeCases.json";
import committed from "./exchangeChange.json";
import { openArchive } from "../projectArchive";
import { setField } from "../designerModel";
import type { RobotDefinition } from "../robotDefinition";
import {
  answered,
  applyEdits,
  canonical,
  checkRelink,
  diffEdits,
  ExchangeError,
  makeChange,
  missingAssets,
  originOf,
  questionsOf,
  rebase,
  resolve,
  withSource,
} from "../draftExchange";

const C = "two_link_arm";
const TCP = { translation_m: [0.2, 0.03, 0.05], rpy_rad: [0, Math.PI / 2, 0] };
const zip = () => Uint8Array.from(atob(cases.archive_base64), (c) => c.charCodeAt(0));

async function opened() {
  const archive = await openArchive(zip());
  const origin = originOf(archive, C, "urdf");
  return { archive, origin, base: JSON.parse(origin.base) as RobotDefinition };
}

/** What the engineer does in the page: place the TCP, give the mesh unit, name the drawing. */
function fixed(base: RobotDefinition): RobotDefinition {
  let d = setField(base, "tool", "transform", TCP);
  d = withSource(d, "frames.tool.transform", "cell drawing 4711 rev B");
  return setField(d, "link1", "geometry.0.mesh.unit", "mm");
}

const code = (run: () => unknown) => {
  try {
    run();
  } catch (e) {
    return (e as ExchangeError).diagnostic.code;
  }
  return "none";
};

describe("a draft from an agent (#304)", () => {
  it("opens with the questions the agent's draft_questions asks, at the same entity paths", async () => {
    const { origin } = await opened();
    expect(origin.projectId).toBe(cases.project_id);
    expect(origin.revision).toBe(cases.revision);
    expect(origin.questions.map((q) => q.path).sort()).toEqual(cases.questions);
    expect(origin.questions.find((q) => q.code === "DEFINITION_MISSING_TRANSFORM")?.at).toBe("frames[2].transform");
  });

  it("writes a change file that is an edit_draft request on the opened revision", async () => {
    const { origin, base } = await opened();
    const d = fixed(base);
    expect(answered(origin, d, "urdf").map((q) => q.code).sort()).toEqual(["DEFINITION_MISSING_TRANSFORM", "DEFINITION_MISSING_UNIT"]);
    expect(questionsOf(C, d, "urdf")).toEqual([]);
    const change = await makeChange(origin, d, "urdf");
    expect(change.expected_revision).toBe(cases.revision);
    expect(change.edits.map((e) => `${e.op} ${e.path}`)).toEqual([
      `set ${C}/links/link1/geometry`,
      `set ${C}/frames/tool/transform`,
      `set ${C}/provenance`,
    ]);
    expect(change.answers.find((a) => a.code === "DEFINITION_MISSING_TRANSFORM")).toEqual({
      code: "DEFINITION_MISSING_TRANSFORM",
      path: `${C}/frames/tool/transform`,
      asked_at_revision: cases.revision,
      source: "cell drawing 4711 rev B",
    });
    // The same edits give the same key, so a second upload is a retry, not a second revision.
    expect((await makeChange(origin, fixed(base), "urdf")).idempotency_key).toBe(change.idempotency_key);
    expect(canonical(applyEdits(C, base, change.edits))).toBe(canonical(d));
    const text = `${JSON.stringify(change, null, 2)}\n`;
    const node = (globalThis as { process?: { env: Record<string, string | undefined>; cwd(): string } }).process;
    if (node?.env.RDSA_WRITE_CASES === "1") {
      const fs = await import(/* @vite-ignore */ ["node", "fs"].join(":"));
      fs.writeFileSync(`${node.cwd()}/src/__tests__/exchangeChange.json`, text); // run from frontend/
    } else expect(change).toEqual(committed);
  });

  it("keeps fields it does not know, and refuses a change it cannot send without loss", async () => {
    const { base } = await opened();
    const withExtension = { ...base, extensions: { vendor_x: { note: "kept" } } } as RobotDefinition;
    const edits = diffEdits(C, withExtension, setField(withExtension, "tool", "transform", TCP));
    expect(edits.map((e) => e.path)).not.toContain(`${C}/extensions`);
    expect((applyEdits(C, withExtension, edits) as { extensions?: unknown }).extensions).toEqual({ vendor_x: { note: "kept" } });
    const unnamed = { ...base } as RobotDefinition & { name?: string };
    delete unnamed.name;
    expect(code(() => diffEdits(C, base, unnamed as RobotDefinition))).toBe("DESIGNER_CHANGE_LOSSY");
    expect(code(() => diffEdits(C, base, { ...base, id: "other" }))).toBe("DESIGNER_CHANGE_FIXED_FIELD");
  });

  it("writes an item again when a field of it was cleared, since a value cannot be set to nothing", async () => {
    const { base } = await opened();
    const cleared = setField(base, "j1", "limit", undefined);
    const edits = diffEdits(C, base, cleared);
    expect(edits.map((e) => `${e.op} ${e.path}`)).toEqual(expect.arrayContaining([`remove ${C}/joints/j1`, `add ${C}/joints`]));
    expect(canonical(applyEdits(C, base, edits))).toBe(canonical(cleared));
  });

  it("refuses to send nothing", async () => {
    const { origin, base } = await opened();
    await expect(makeChange(origin, base, "urdf")).rejects.toMatchObject({ diagnostic: { code: "DESIGNER_CHANGE_EMPTY" } });
  });
});

describe("a newer revision of the draft (#304)", () => {
  it("makes my edits again on the agent's newer revision when they touch other things", async () => {
    const { base } = await opened();
    const theirs = setField(base, "@component", "name", "Renamed by the agent");
    const out = rebase(C, base, fixed(base), theirs);
    expect(out.conflicts).toEqual([]);
    expect(out.merged.name).toBe("Renamed by the agent");
    expect(out.merged.frames?.find((f) => f.id === "tool")?.transform).toEqual(TCP);
  });

  it("asks which side wins when both changed the same entity, and applies only that choice", async () => {
    const { base } = await opened();
    const agents = { translation_m: [0.25, 0, 0.05], rpy_rad: [0, 0, 0] };
    const theirs = setField(base, "tool", "transform", agents);
    const out = rebase(C, base, fixed(base), theirs);
    expect(out.conflicts.map((c) => c.key)).toEqual([`${C}/frames/tool/transform`, `${C}/provenance`]);
    expect(out.merged.frames?.find((f) => f.id === "tool")?.transform).toEqual(agents);
    const choices = Object.fromEntries(out.conflicts.map((c) => [c.key, "mine" as const]));
    expect(resolve(C, out, choices).frames?.find((f) => f.id === "tool")?.transform).toEqual(TCP);
    const kept = resolve(C, out, {});
    expect(kept.frames?.find((f) => f.id === "tool")?.transform).toEqual(agents);
    // My mesh unit touched nothing the agent changed, so it is kept either way.
    expect(kept.links?.find((l) => l.id === "link1")?.geometry?.[0].mesh?.unit).toBe("mm");
  });
});

describe("files a draft names but does not hold (#304)", () => {
  it("lists them, and a picked file is compared with the project's record", async () => {
    const { base } = await opened();
    const missing = missingAssets(base, new Map());
    expect(missing.map((m) => [m.path, m.links])).toEqual([
      ["meshes/base.stl", ["base_link"]],
      ["meshes/link1.stl", ["link1"]],
    ]);
    expect(missingAssets(base, new Map([["meshes/base.stl", new Uint8Array([1])]])).map((m) => m.path)).toEqual(["meshes/link1.stl"]);
    const bytes = new TextEncoder().encode("solid a\nendsolid a\n");
    const digest = [...new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))].map((b) => b.toString(16).padStart(2, "0")).join("");
    const recorded = { ...missing[0], record: { sha256: digest, size: bytes.length, mode: "reference" as const } };
    expect(await checkRelink(recorded, bytes)).toEqual({ status: "match" });
    expect((await checkRelink(recorded, new Uint8Array([0]))).status).toBe("differs");
    expect((await checkRelink(missing[0], bytes)).status).toBe("unrecorded");
  });

});

describe("an edit of mine on an item the agent deleted (#455)", () => {
  const tool = (d: RobotDefinition) => d.frames?.find((f) => f.id === "tool");
  const without = (d: RobotDefinition, collection: "frames" | "links" | "joints", ids: string[]): RobotDefinition => ({
    ...d,
    [collection]: (d[collection] as { id: string }[]).filter((i) => !ids.includes(i.id)),
  });

  it("puts back the whole frame I renamed when I keep mine over the agent's deletion", async () => {
    const { base } = await opened();
    const mine = setField(base, "tool", "name", "Tool tip");
    const theirs = without(base, "frames", ["tool"]);
    const out = rebase(C, base, mine, theirs);
    expect(out.conflicts.map((c) => c.key)).toEqual([`${C}/frames/tool`]);
    expect(out.conflicts[0].restore?.item).toMatchObject({ id: "tool", name: "Tool tip", link: "link1" });
    const kept = resolve(C, out, { [`${C}/frames/tool`]: "mine" });
    expect(tool(kept)).toEqual(tool(mine));
    expect(tool(resolve(C, out, { [`${C}/frames/tool`]: "theirs" }))).toBeUndefined();
  });

  it("makes two edits of mine on a deleted frame one choice", async () => {
    const { base } = await opened();
    let mine = setField(base, "tool", "name", "Tool tip");
    mine = setField(mine, "tool", "transform", TCP);
    const theirs = without(base, "frames", ["tool"]);
    const out = rebase(C, base, mine, theirs);
    const frame = out.conflicts.filter((c) => c.key === `${C}/frames/tool`);
    expect(frame).toHaveLength(1);
    expect(frame[0].mine.map((e) => e.path).sort()).toEqual([`${C}/frames/tool/name`, `${C}/frames/tool/transform`]);
    const choices = Object.fromEntries(out.conflicts.map((c) => [c.key, "mine" as const]));
    expect(tool(resolve(C, out, choices))).toMatchObject({ name: "Tool tip", transform: TCP, link: "link1" });
  });

  it("deletes or keeps the frame the agent edited and I deleted, as chosen", async () => {
    const { base } = await opened();
    const mine = without(base, "frames", ["tool"]);
    const theirs = setField(base, "tool", "name", "Agent's tool");
    const out = rebase(C, base, mine, theirs);
    expect(out.conflicts.map((c) => c.key)).toEqual([`${C}/frames/tool`]);
    expect(out.conflicts[0].restore).toBeUndefined();
    expect(tool(resolve(C, out, { [`${C}/frames/tool`]: "mine" }))).toBeUndefined();
    expect(tool(resolve(C, out, { [`${C}/frames/tool`]: "theirs" }))?.name).toBe("Agent's tool");
  });

  it("refuses to put a frame back on a link the agent deleted, and says what to do", async () => {
    const { base } = await opened();
    const mine = setField(base, "tool", "name", "Tool tip");
    const theirs = without(without(without(base, "frames", ["tool", "flange"]), "joints", ["j1"]), "links", ["link1"]);
    const out = rebase(C, base, mine, theirs);
    const choices = Object.fromEntries(out.conflicts.map((c) => [c.key, "mine" as const]));
    let thrown: unknown;
    try {
      resolve(C, out, choices);
    } catch (e) {
      thrown = e;
    }
    expect(thrown).toBeInstanceOf(ExchangeError);
    expect((thrown as ExchangeError).diagnostic).toMatchObject({ code: "DESIGNER_MERGE_BROKEN" });
    expect((thrown as ExchangeError).diagnostic.next_action).toMatch(/newer revision/);
    // The newer side still resolves.
    const theirsChoice = Object.fromEntries(out.conflicts.map((c) => [c.key, "theirs" as const]));
    expect(tool(resolve(C, out, theirsChoice))).toBeUndefined();
  });

  it("makes a change file against the newer revision from a merge that kept my frame", async () => {
    const { origin, base } = await opened();
    const mine = setField(base, "tool", "name", "Tool tip");
    const theirs = without(base, "frames", ["tool"]);
    const merged = resolve(C, rebase(C, base, mine, theirs), { [`${C}/frames/tool`]: "mine" });
    const newer = { ...origin, revision: origin.revision + 1, base: JSON.stringify(theirs) };
    const file = await makeChange(newer, merged, "urdf");
    expect(file.expected_revision).toBe(origin.revision + 1);
    expect(file.edits).toEqual([{ op: "add", path: `${C}/frames`, value: tool(mine) }]);
    expect(tool(applyEdits(C, theirs, file.edits))).toEqual(tool(mine));
  });
});

