import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { connectJointStates, RETRY_MS, SILENCE_MS } from "../jointSocket";
import type { LiveState } from "../liveJoints";

let sockets: MockSocket[];

class MockSocket {
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  constructor(public url: string) {
    sockets.push(this);
  }
  close() {
    this.closed = true;
  }
}

const GOOD = '{"joints":{"a":0.5},"ages":{"a":0}}';
let states: LiveState[];
let close: () => void;

beforeEach(() => {
  vi.useFakeTimers();
  sockets = [];
  states = [];
  close = connectJointStates(
    "ws://x/ws/joint_states",
    (state) => states.push(state),
    MockSocket as unknown as typeof WebSocket,
  );
});
afterEach(() => {
  close();
  vi.useRealTimers();
});

const last = () => states[states.length - 1];

describe("connectJointStates", () => {
  it("forwards the joints, and ends when told to", () => {
    sockets[0].onmessage!({ data: GOOD });
    expect(last()).toEqual({ joints: { a: 0.5 }, ages: { a: 0 }, description: null });
    close();
    expect(sockets[0].closed).toBe(true);
    vi.advanceTimersByTime(60_000);
    expect(sockets).toHaveLength(1);
    expect(states).toHaveLength(1);
  });

  it("keeps the reason of a failed start in view, and tries again", () => {
    sockets[0].onmessage!({ data: '{"error":"No module named rclpy"}' });
    expect(last().error).toBe("No module named rclpy");
    vi.advanceTimersByTime(RETRY_MS);
    expect(sockets).toHaveLength(2);
    // The new connection alone is no reason to call it live.
    expect(last().error).toBe("No module named rclpy");
    sockets[1].onmessage!({ data: GOOD });
    expect(last().error).toBeUndefined();
  });

  it.each(["onclose", "onerror"] as const)("connects again after %s", (event) => {
    sockets[0].onmessage!({ data: GOOD });
    sockets[0][event]!();
    expect(last()).toMatchObject({ joints: {}, error: "no connection to the app" });
    vi.advanceTimersByTime(RETRY_MS);
    sockets[1].onmessage!({ data: GOOD });
    expect(last().joints).toEqual({ a: 0.5 });
  });

  it("keeps the description until the app sends another, or the connection ends", () => {
    const send = (n: number, more: object) =>
      sockets[n].onmessage!({ data: JSON.stringify({ joints: {}, ages: {}, ...more }) });
    send(0, { description: "<robot/>" });
    send(0, {});
    expect(last().description).toBe("<robot/>");
    send(0, { description: null });
    send(0, {});
    expect(last().description).toBeNull();
    send(0, { description: "<robot/>" });
    sockets[0].onclose!();
    vi.advanceTimersByTime(RETRY_MS);
    send(1, {});
    expect(last().description).toBeNull();
  });

  it("does not trust a connection that went silent", () => {
    sockets[0].onmessage!({ data: GOOD });
    vi.advanceTimersByTime(SILENCE_MS);
    expect(last().error).toMatch(/does not answer/);
    expect(sockets[0].closed).toBe(true);
  });

  it("survives an unreadable message", () => {
    sockets[0].onmessage!({ data: "<html>" });
    expect(last().error).toMatch(/unreadable/);
  });

  it("does not try again after it was ended", () => {
    sockets[0].onclose!();
    close();
    vi.advanceTimersByTime(60_000);
    expect(sockets).toHaveLength(1);
  });
});
