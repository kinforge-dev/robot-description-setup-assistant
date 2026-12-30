import { afterEach, describe, expect, it, vi } from "vitest";
import { frameLoop } from "../frameLoop";

let frames: FrameRequestCallback[] = [];
vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) =>
  frames.push(callback),
);
vi.stubGlobal("cancelAnimationFrame", (id: number) => {
  frames[id - 1] = () => {};
});
const next = () => {
  const now = frames;
  frames = [];
  now.forEach((callback) => callback(0));
  return now.length;
};
afterEach(() => {
  frames = [];
});

describe("frameLoop (#200)", () => {
  it("draws while something moves, and then asks for no more frames", () => {
    let moving = 3;
    const draw = vi.fn(() => --moving > 0);
    const loop = frameLoop(draw);
    loop.wake();
    while (next());
    expect(draw).toHaveBeenCalledTimes(3);
    expect(frames).toHaveLength(0);
  });

  it("wakes up once, however often it is woken", () => {
    const draw = vi.fn(() => false);
    const loop = frameLoop(draw);
    loop.wake();
    loop.wake();
    loop.wake();
    expect(next()).toBe(1);
    loop.wake();
    expect(next()).toBe(1);
    expect(draw).toHaveBeenCalledTimes(2);
  });

  it("is woken from within a frame", () => {
    const loop = frameLoop(() => {
      loop.wake(); // a change during drawing, such as a joint that moved
      return false;
    });
    loop.wake();
    next();
    expect(frames).toHaveLength(1);
  });

  it("draws nothing after it is stopped", () => {
    const draw = vi.fn(() => true);
    const loop = frameLoop(draw);
    loop.wake();
    loop.stop();
    next();
    expect(draw).not.toHaveBeenCalled();
  });
});
