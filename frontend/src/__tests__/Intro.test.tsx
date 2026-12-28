import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Intro } from "../Intro";

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const wait = (ms: number) => act(() => vi.advanceTimersByTime(ms));
/** Until all lines are there, but the intro is not over. */
const type = () => {
  for (let line = 0; line < 5; line++) wait(130);
};

describe("Intro", () => {
  it("types out the name, then calls onDone", () => {
    const onDone = vi.fn();
    render(<Intro onDone={onDone} />);
    type();
    expect(screen.getByText("$ rdsa --init")).toBeInTheDocument();
    expect(onDone).not.toHaveBeenCalled();
    wait(1000);
    expect(onDone).toHaveBeenCalledOnce();
  });

  it("does not wait for a slow catalog, nor calls it ready", () => {
    const onDone = vi.fn();
    render(<Intro onDone={onDone} />);
    type();
    expect(screen.getByText(/loading the catalog/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/ok|ready/);
    wait(1000);
    expect(onDone).toHaveBeenCalledOnce();
  });

  it("says that the catalog could not be loaded", () => {
    render(<Intro onDone={vi.fn()} failed />);
    type();
    expect(screen.getByText(/catalog could not be loaded/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/ok|ready/);
  });

  it("shows the size of the catalog as soon as it is known", () => {
    const { rerender } = render(<Intro onDone={vi.fn()} />);
    type();
    rerender(<Intro onDone={vi.fn()} robotCount={453} />);
    expect(screen.getByText(/453 robots, grippers and bases/)).toBeInTheDocument();
    expect(screen.queryByText(/loading/)).not.toBeInTheDocument();
  });

  it("does not play with reduced motion", () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true }));
    const onDone = vi.fn();
    render(<Intro onDone={onDone} />);
    expect(onDone).toHaveBeenCalled();
  });
});
