import { describe, expect, it } from "vitest";
import { CONNECTING, DEFAULT_SOURCE, failed, liveStatus, parseJointMessage } from "../liveJoints";

describe("parseJointMessage", () => {
  it("reads the joints and their ages", () => {
    expect(parseJointMessage('{"joints":{"a":0.5},"ages":{"a":0.1}}')).toEqual({
      joints: { a: 0.5 },
      ages: { a: 0.1 },
    });
  });

  it("reads the topics and the description, if they come", () => {
    const message = { joints: {}, ages: {}, topics: ["/a"], description: "<robot/>" };
    expect(parseJointMessage(JSON.stringify(message))).toEqual(message);
    expect(parseJointMessage('{"joints":{},"ages":{},"description":null}').description).toBeNull();
  });

  it("keeps an error, and never makes joints of it", () => {
    expect(parseJointMessage('{"error":"no ros","joints":{}}').error).toBe("no ros");
  });

  it.each(["", "null", "[]", "{}", '{"joints":{"a":"x"},"ages":{}}', '{"joints":{"a":NaN}}'])(
    "calls %j unreadable",
    (data) => expect(parseJointMessage(data).error).toMatch(/unreadable/),
  );
});

const SAME = { same: true, text: "it matches" };
const OTHER = { same: false, text: "it is another" };

describe("liveStatus", () => {
  const model = ["a", "b"];
  const status = (joints: Record<string, number>, ages: Record<string, number>) =>
    liveStatus({ joints, ages }, model, DEFAULT_SOURCE, SAME);

  it("is live only when ROS moves every joint of the model", () => {
    const live = status({ a: 1, b: 2, other: 3 }, { a: 0, b: 0.4, other: 99 });
    expect(live).toMatchObject({ kind: "live", pose: { a: 1, b: 2 } });
    expect(live.text).toContain("all 2 joints");
  });

  it("says how many joints it covers", () => {
    const partial = status({ a: 1 }, { a: 0 });
    expect(partial).toMatchObject({ kind: "partial", pose: { a: 1 } });
    expect(partial.text).toContain("1 of 2");
  });

  it("does not count a joint that has stopped", () => {
    expect(status({ a: 1, b: 2 }, { a: 0, b: 30 })).toMatchObject({
      kind: "partial",
      pose: { a: 1 },
    });
  });

  it("goes from fresh to stale and back", () => {
    expect(status({ a: 1, b: 2 }, { a: 0, b: 0 }).kind).toBe("live");
    const stale = status({ a: 1, b: 2 }, { a: 12, b: 13.4 });
    expect(stale).toMatchObject({ kind: "stale", pose: {} });
    expect(stale.text).toContain("12 s ago");
    expect(status({ a: 1, b: 2 }, { a: 0, b: 0 }).kind).toBe("live");
  });

  it.each([
    ["nothing", {}, /nothing has come/i],
    ["joints of another robot", { x: 1 }, /no joint of this model/],
  ])("is not live with %s", (_, joints, text) => {
    const waiting = status(joints, { x: 0 });
    expect(waiting).toMatchObject({ kind: "waiting", pose: {} });
    expect(waiting.text).toMatch(text);
  });

  it("is for the model in view, not for the last one", () => {
    const state = { joints: { a: 1, b: 2 }, ages: { a: 0, b: 0 } };
    expect(liveStatus(state, ["a", "b"], DEFAULT_SOURCE, SAME).kind).toBe("live");
    expect(liveStatus(state, ["c"])).toMatchObject({ kind: "waiting", pose: {} });
    expect(liveStatus(state, []).text).toMatch(/no joints to move/);
  });

  it("does not know a robot by its joint names", () => {
    // Two models with the same names, and the same fresh joints.
    const state = { joints: { a: 1, b: 2 }, ages: { a: 0, b: 0 } };
    const unknown = liveStatus(state, model);
    expect(unknown).toMatchObject({ kind: "unverified", pose: { a: 1, b: 2 } });
    expect(unknown.robot).toMatch(/not verified/);
    const other = liveStatus(state, model, DEFAULT_SOURCE, OTHER);
    expect(other).toMatchObject({ kind: "mismatch", pose: {}, robot: "it is another" });
    // Only when the user says so, and it is still not called live.
    const anyway = liveStatus(state, model, DEFAULT_SOURCE, OTHER, true);
    expect(anyway).toMatchObject({ kind: "unverified", pose: { a: 1, b: 2 } });
    expect(anyway.robot).toBe("it is another");
  });

  it("takes exactly the joints with the prefix", () => {
    const joints = { a: 9, b: 9, cell_a_a: 1, cell_a_b: 2, cell_b_a: 3, cell_b_b: 4 };
    const ages = Object.fromEntries(Object.keys(joints).map((name) => [name, 0]));
    const from = (prefix: string) =>
      liveStatus({ joints, ages }, model, { topic: "/cells", prefix }).pose;
    expect(from("cell_a_")).toEqual({ a: 1, b: 2 });
    expect(from("cell_b_")).toEqual({ a: 3, b: 4 });
    expect(from("")).toEqual({ a: 9, b: 9 });
    expect(from("cell_")).toEqual({});
  });

  it("does not guess a prefix, but says what the names are", () => {
    const { kind, text } = status({ cell_a_a: 1, cell_a_b: 2 }, { cell_a_a: 0, cell_a_b: 0 });
    expect(kind).toBe("waiting");
    expect(text).toContain("It has cell_a_a, for example");
  });

  it("names its topic", () => {
    const text = (joints: Record<string, number>) =>
      liveStatus({ joints, ages: joints }, model, { topic: "/x/joints", prefix: "" }).text;
    for (const joints of [{}, { a: 0 }, { a: 0, b: 0 }, { c: 0 }]) {
      expect(text(joints as Record<string, number>)).toContain("/x/joints");
    }
  });

  it("shows why there is no connection", () => {
    expect(liveStatus(CONNECTING, model).kind).toBe("waiting");
    expect(liveStatus(failed("no rclpy"), model)).toMatchObject({ kind: "error", pose: {} });
    expect(liveStatus(failed("no rclpy"), model).text).toContain("no rclpy");
  });
});
