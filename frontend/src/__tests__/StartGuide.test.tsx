// The three ways in, what the page can check, and resuming a draft (#332).
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Capabilities, StartPaths } from "../StartGuide";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const service = () => within(screen.getByRole("region", { name: "What works here" })).getByText("RDSA service.").parentElement!.parentElement!;
const show = (props: Partial<Parameters<typeof StartPaths>[0]> = {}) => {
  const handlers = { onBrowse: vi.fn(), onBuild: vi.fn(), onDesign: vi.fn() };
  render(
    <>
      <StartPaths {...handlers} {...props} />
      <Capabilities />
    </>,
  );
  return handlers;
};

describe("start paths", () => {
  it("offers three ways in, each saying what needs RDSA on your computer", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    const { onBrowse, onBuild, onDesign } = show();
    const paths = screen.getByRole("list", { name: "Ways to start" });
    expect(within(paths).getAllByRole("heading").map((h) => h.textContent)).toEqual(["Browse and assemble", "Create from geometry", "Inspect a description"]);
    expect(within(paths).getAllByText(/^Here:|^Needs RDSA/)).toHaveLength(3);
    fireEvent.click(screen.getByRole("button", { name: "Browse robots" }));
    fireEvent.click(screen.getByRole("button", { name: "Build an assembly" }));
    fireEvent.click(screen.getByRole("button", { name: "Open the Robot Designer" }));
    expect([onBrowse, onBuild, onDesign].map((f) => f.mock.calls.length)).toEqual([1, 1, 1]);
  });

  it("writes the inspect command for a folder with spaces, ready to copy", async () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    const writeText = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    show();
    fireEvent.change(screen.getByLabelText("Folder"), { target: { value: "~/robots/my arm" } });
    fireEvent.change(screen.getByLabelText("File or package in it"), { target: { value: "arm.urdf" } });
    const command = screen.getByLabelText("Command that inspects the description");
    expect(command.textContent).toBe("rdsa --input ~/'robots/my arm' inspect --set path=arm.urdf");
    await act(async () => fireEvent.click(within(command.parentElement!).getByRole("button", { name: /Copy/ })));
    expect(writeText).toHaveBeenCalledWith("rdsa --input ~/'robots/my arm' inspect --set path=arm.urdf");
    expect(within(command.parentElement!).getByRole("button", { name: /Copied/ })).toBeInTheDocument();
  });

  it("never claims what it cannot see: ROS, MCP and simulators are UNKNOWN", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    show();
    const region = screen.getByRole("region", { name: "What works here" });
    expect(within(region).getByText("ROS 2, MCP and simulators.").parentElement!.parentElement!).toHaveTextContent(/^UNKNOWN/);
    expect(within(region).getByText("This page.").parentElement!.parentElement!).toHaveTextContent(/^PASS/);
    expect(within(region).getByLabelText(/lists what RDSA can do/).textContent).toBe("rdsa capabilities");
  });

  it("checks the local service, says when it does not answer, and checks again", async () => {
    let answer: (r: Response) => void = () => {};
    const fetch = vi.fn(() => new Promise<Response>((resolve, reject) => ((answer = resolve), void reject)));
    vi.stubGlobal("fetch", fetch);
    show();
    expect(service()).toHaveTextContent(/^CHECKING/);
    await act(async () => answer(new Response(JSON.stringify({ status: "ok" }), { status: 200 })));
    expect(service()).toHaveTextContent(/^PASS/);
    fetch.mockImplementation(() => Promise.resolve(new Response("", { status: 502 })));
    await act(async () => fireEvent.click(within(service()).getByRole("button", { name: /Check again/ })));
    expect(service()).toHaveTextContent(/^FAIL.*No answer from the RDSA service \(HTTP 502\)/);
    fetch.mockImplementation(() => Promise.reject(new TypeError("Failed to fetch")));
    await act(async () => fireEvent.click(within(service()).getByRole("button", { name: /Check again/ })));
    expect(service()).toHaveTextContent(/^FAIL.*your work in this tab stays/);
    expect(fetch).toHaveBeenCalledWith(expect.stringMatching(/api\/health$/), expect.anything());
  });

  it("lets a slow check be cancelled", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init: RequestInit) => new Promise((_resolve, reject) => init.signal!.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))))),
    );
    show();
    await act(async () => fireEvent.click(within(service()).getByRole("button", { name: /Cancel/ })));
    expect(service()).toHaveTextContent(/^UNKNOWN.*cancelled/);
  });

  it("offers to resume a draft still in this tab", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    const { onDesign } = show({ draft: { name: "Parallel jaws, 85 mm", unsaved: true } });
    expect(screen.getByRole("status")).toHaveTextContent("Your draft Parallel jaws, 85 mm is still in this tab, with unsaved changes.");
    fireEvent.click(screen.getByRole("button", { name: "Resume it" }));
    expect(onDesign).toHaveBeenCalledOnce();
  });
});

describe("start paths on the website", () => {
  it("does not ask a service that is not there", async () => {
    vi.resetModules();
    vi.doMock("../site", async (actual) => ({ ...(await actual<typeof import("../site")>()), HOSTED: true }));
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const { Capabilities: OnWebsite } = await import("../StartGuide");
    render(<OnWebsite />);
    vi.doUnmock("../site");
    expect(service()).toHaveTextContent(/^NOT_RUN.*This website has no RDSA service/);
    expect(fetch).not.toHaveBeenCalled();
  });
});
