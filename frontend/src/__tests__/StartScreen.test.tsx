import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import pkg from "../../package.json";
import { StartScreen } from "../StartScreen";

function show() {
  const onBegin = vi.fn();
  const onBuild = vi.fn();
  render(
    <StartScreen
      onBegin={onBegin}
      onBuild={onBuild}
      theme="light"
      onThemeToggle={vi.fn()}
      robotCount={458}
    />,
  );
  return { onBegin, onBuild };
}

describe("StartScreen", () => {
  it("shows the logo as title and the size of the catalog", () => {
    show();
    expect(
      screen.getByRole("heading", { level: 1, name: /robot description/i }),
    ).toBeInTheDocument();
    expect(screen.getByText(/458 robots/)).toBeInTheDocument();
  });

  it("shows the version of the release, with a link to its notes (#223)", () => {
    show();
    const version = pkg.version;
    const link = screen.getByRole("link", { name: `Version ${version}` });
    expect(link).toHaveAttribute(
      "href",
      `https://github.com/tinfoilmoon/robot-description-setup-assistant/releases/tag/v${version}`,
    );
  });

  it("says what comes after the download (#223)", () => {
    show();
    const steps = screen.getByRole("list", { name: /ways to start/i });
    expect(steps).toHaveTextContent(/pick/i);
    expect(steps).toHaveTextContent(/ros2 launch/);
    fireEvent.click(screen.getByRole("button", { name: "About this app" }));
    expect(screen.getByRole("link", { name: /moveit/i })).toHaveAttribute(
      "href",
      expect.stringContaining("docs/next-steps.md"),
    );
  });

  it("keeps what works here and the notes behind two icons, opened by a tap", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    show();
    const works = screen.getByRole("button", { name: "What works here" });
    const about = screen.getByRole("button", { name: "About this app" });
    expect(screen.queryByRole("region", { name: "What works here" })).toBeNull();
    expect(screen.queryByRole("link", { name: /moveit/i })).toBeNull();
    fireEvent.click(works);
    expect(works).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("region", { name: "What works here" })).toBeInTheDocument();
    fireEvent.click(about);
    expect(works).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("region", { name: "What works here" })).toBeNull();
    expect(screen.getByRole("link", { name: /moveit/i })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(about).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(works);
    fireEvent.click(works);
    expect(screen.queryByRole("region", { name: "What works here" })).toBeNull();
    vi.unstubAllGlobals();
  });

  it("moves the robots, in the colors of the theme", () => {
    const { container } = render(
      <StartScreen onBegin={vi.fn()} onBuild={vi.fn()} theme="dark" onThemeToggle={vi.fn()} />,
    );
    const video = container.querySelector("video");
    expect(video?.getAttribute("src")).toMatch(/start-robots-dark\.mp4$/);
    expect(video?.muted).toBe(true);
  });

  it("shows the robots still when motion is reduced", () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true }));
    const { container } = render(
      <StartScreen onBegin={vi.fn()} onBuild={vi.fn()} theme="light" onThemeToggle={vi.fn()} />,
    );
    vi.unstubAllGlobals();
    expect(container.querySelector("video")).toBeNull();
    expect(container.querySelector("img.start-robots")?.getAttribute("src")).toMatch(
      /start-robots\.webp$/,
    );
  });

  it("leads to the catalog and to the assembly builder", () => {
    const { onBegin, onBuild } = show();
    fireEvent.click(screen.getByRole("button", { name: /browse robots/i }));
    expect(onBegin).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("button", { name: /build an assembly/i }));
    expect(onBuild).toHaveBeenCalledOnce();
  });
});

describe("StartScreen on the website", () => {
  it("says which robots are only in the app on your computer (#193)", async () => {
    vi.resetModules();
    vi.doMock("../site", async (actual) => ({
      ...(await actual<typeof import("../site")>()),
      HOSTED: true,
    }));
    const { StartScreen: OnWebsite } = await import("../StartScreen");
    render(
      <OnWebsite onBegin={vi.fn()} onBuild={vi.fn()} theme="light" onThemeToggle={vi.fn()} />,
    );
    vi.doUnmock("../site");
    fireEvent.click(screen.getByRole("button", { name: "About this website" }));
    expect(screen.getByText(/UR20 and UR30 are only in the app/)).toBeInTheDocument();
  });
});
