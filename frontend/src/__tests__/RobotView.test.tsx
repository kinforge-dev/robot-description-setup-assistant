import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { RobotView } from "../RobotView";
import { part } from "./fixtures";

vi.mock("../lazy", () => ({ ModelView: ({ children }: { children: unknown }) => children }));

describe("the view of one robot", () => {
  it("links to a bug report about this model (#223)", () => {
    const robot = part({ id: "kr_10_r1100", display_name: "KR 10 R1100", category: "kuka" });
    render(<RobotView robot={robot} onClose={vi.fn()} onUseInAssembly={vi.fn()} />);
    const link = screen.getByRole("link", { name: /report a problem with this model/i });
    const url = new URL(link.getAttribute("href")!);
    expect(url.pathname).toBe("/kinforge-dev/robot-description-setup-assistant/issues/new");
    expect(url.searchParams.get("template")).toBe("bug.yml");
    expect(url.searchParams.get("title")).toContain("KR 10 R1100 (kr_10_r1100)");
  });
});
