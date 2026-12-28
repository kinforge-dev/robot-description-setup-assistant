import { describe, expect, it } from "vitest";
import { CONNECTING, failed, liveStatus, parseJointMessage } from "../liveJoints";

describe("parseJointMessage", () => {
  it("reads the joints and their ages", () => {
    expect(parseJointMessage('{"joints":{"a":0.5},"ages":{"a":0.1}}')).toEqual({
      joints: { a: 0.5 },
      ages: { a: 0.1 },
    });
  });

  it("keeps an error, and never makes joints of it", () => {
    expect(parseJointMessage('{"error":"no ros","joints":{}}').error).toBe("no ros");
  });

  it.each(["", "null", "[]", "{}", '{"joints":{"a":"x"},"ages":{}}', '{"joints":{"a":NaN}}'])(
    "calls %j unreadable",
    (data) => expect(parseJointMessage(data).error).toMatch(/unreadable/),
  );
});

describe("liveStatus", () => {
  const model = ["a", "b"];
  const status = (joints: Record<string, number>, ages: Record<string, number>) =>
    liveStatus({ joints, ages }, model);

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
    expect(liveStatus(state, ["a", "b"]).kind).toBe("live");
    expect(liveStatus(state, ["c"])).toMatchObject({ kind: "waiting", pose: {} });
    expect(liveStatus(state, []).text).toMatch(/no joints to move/);
  });

  it("shows why there is no connection", () => {
    expect(liveStatus(CONNECTING, model).kind).toBe("waiting");
    expect(liveStatus(failed("no rclpy"), model)).toMatchObject({ kind: "error", pose: {} });
    expect(liveStatus(failed("no rclpy"), model).text).toContain("no rclpy");
  });
});
