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

  it("shows the version of the release, with a link to its notes", () => {
    show();
    const version = pkg.version;
    const link = screen.getByRole("link", { name: `Version ${version}` });
    expect(link).toHaveAttribute(
      "href",
      `https://github.com/sshaizkhan/robot-description-setup-assistant/releases/tag/v${version}`,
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
