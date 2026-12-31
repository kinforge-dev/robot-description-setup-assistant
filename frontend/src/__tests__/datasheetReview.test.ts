/** The page's replay of a datasheet review against the Python review (#420). */
import { describe, expect, it } from "vitest";
import cases from "./datasheetCases.json";
import { claims, decisionFile, mustSupersede, readReview, where, withDecisions } from "../datasheetReview";

const review = readReview(cases.events as Record<string, unknown>[]);

describe("datasheet review in the browser", () => {
  it("finds the statuses and conflicts the Python review finds", () => {
    expect(review.sequence).toBe(cases.events.length);
    expect(review.entries.map((e) => ({ id: e.proposal.id, status: e.status, conflicts: [...e.conflicts].sort() }))).toEqual(cases.entries);
  });

  it("lists the same open claims", () => {
    expect(claims(review, "rx2")).toEqual(cases.claims);
  });

  it("names the proposals an approval must supersede, as decide refuses otherwise", () => {
    for (const [id, expected] of Object.entries(cases.must_supersede)) expect([...mustSupersede(review, id)].sort()).toEqual(expected);
  });

  it("skips other evidence and other major versions", () => {
    const mixed = readReview([{ kind: "rdsa.other", sequence: 1 }, { ...(cases.events[0] as object), version: "2.0" }]);
    expect(mixed.sequence).toBe(0);
  });

  it("shows decisions before they are written, and writes them as a decision file", () => {
    const pending = review.entries.find((e) => e.status === "pending" && !mustSupersede(review, e.proposal.id).length)!;
    const after = withDecisions(review, [{ proposal: pending.proposal.id, action: "reject", note: "not this one" }], "Shah");
    expect(after.entries.find((e) => e.proposal.id === pending.proposal.id)!.status).toBe("rejected");
    expect(review.entries.find((e) => e.proposal.id === pending.proposal.id)!.status).toBe("pending");
    const file = decisionFile("rx2", "rx2", 3, review, "Shah", [{ proposal: pending.proposal.id, action: "approve", page: 2 }]);
    expect(file).toMatchObject({ schema: "rdsa.datasheet-decision", version: "1.0", expected_revision: 3, review_sequence: review.sequence, by: "Shah" });
    expect(file.decisions[0]).toEqual({ proposal: pending.proposal.id, action: "approve", note: "", supersedes: [], page: 2 });
  });

  it("writes locators as the review does", () => {
    expect(where({ document: "d", sha256: "", page: 2 })).toBe("page 2");
    expect(where({ document: "d", sha256: "", sheet: "Loads", cell: "A2", row: 2 })).toBe("sheet Loads, cell A2");
    expect(where({ document: "d", sha256: "", row: 4 })).toBe("row 4");
    expect(where({ document: "d", sha256: "" })).toBe("document");
  });
});
