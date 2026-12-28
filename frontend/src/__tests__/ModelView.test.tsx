import { act, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchUrdf, type PartIds, type UrdfResponse } from "../api";
import { ModelView } from "../ModelView";

vi.mock("../api", async (orig) => ({
  ...(await orig<typeof import("../api")>()),
  fetchUrdf: vi.fn(),
}));

// Viewer3D pulls in three.js/WebGL which jsdom cannot run; stub it.
vi.mock("../Viewer3D", () => ({
  Viewer3D: ({ urdfXml, children }: { urdfXml: string; children?: ReactNode }) => (
    <div>
      <div data-testid="viewer">{urdfXml}</div>
      {children}
    </div>
  ),
}));

/** Answers that the test gives when and in the order it wants. */
let answers: Record<string, { ok: (a: UrdfResponse) => void; fail: (e: Error) => void }>;
const key = ({ arm, end_effector, base }: PartIds) =>
  [arm, end_effector, base].filter(Boolean).join("+");

beforeEach(() => {
  answers = {};
  vi.mocked(fetchUrdf).mockImplementation(
    (ids) =>
      new Promise((ok, fail) => {
        answers[key(ids)] = { ok, fail };
      }),
  );
});

const good = (name: string) =>
  act(async () => answers[name].ok({ urdf_xml: name, mesh_base: "/meshes" }));
const bad = (name: string) =>
  act(async () =>
    answers[name].ok({ urdf_xml: "", mesh_base: "/meshes", error: `${name} is broken` }),
  );
const link = () => screen.queryByRole("link", { name: /download/i });
const button = () => screen.getByRole("button", { name: /download/i });

describe("the download of a model", () => {
  it("is there only when that model is shown", async () => {
    const { rerender } = render(<ModelView ids={{ arm: "a" }} />);
    expect(link()).toBeNull();
    expect(button()).toBeDisabled();
    await good("a");
    expect(link()).toHaveAttribute("href", "/api/assembly/package?arm=a");

    // The old model stays in view, but its download would be the new one.
    rerender(<ModelView ids={{ arm: "b" }} />);
    expect(screen.getByTestId("viewer")).toHaveTextContent("a");
    expect(link()).toBeNull();
    expect(button()).toHaveAccessibleDescription(/wait until the model is loaded/i);
    await good("b");
    expect(link()).toHaveAttribute("href", "/api/assembly/package?arm=b");
  });

  it("looks at the tool and the base too", async () => {
    const { rerender } = render(<ModelView ids={{ arm: "a" }} />);
    await good("a");
    for (const ids of [
      { arm: "a", end_effector: "t" },
      { arm: "a", end_effector: "t", base: "s" },
      { arm: "a", base: "s" },
    ]) {
      rerender(<ModelView ids={ids} />);
      expect(link()).toBeNull();
      await good(key(ids));
      expect(link()).not.toBeNull();
    }
  });

  it("belongs to the last choice when answers come in another order", async () => {
    const { rerender } = render(<ModelView ids={{ arm: "a" }} />);
    rerender(<ModelView ids={{ arm: "b" }} />);
    rerender(<ModelView ids={{ arm: "c" }} />);
    await good("b");
    expect(screen.queryByTestId("viewer")).toBeNull();
    expect(link()).toBeNull();
    await good("c");
    await good("a");
    expect(screen.getByTestId("viewer")).toHaveTextContent("c");
    expect(link()).toHaveAttribute("href", "/api/assembly/package?arm=c");
  });

  it("is not there for a broken model, and comes back with the next one", async () => {
    const { rerender } = render(<ModelView ids={{ arm: "a" }} />);
    await good("a");
    rerender(<ModelView ids={{ arm: "b" }} />);
    await bad("b");
    expect(screen.getByRole("alert")).toHaveTextContent("b is broken");
    expect(link()).toBeNull();
    expect(button()).toHaveAccessibleDescription(/no package/i);
    expect(screen.queryByTestId("viewer")).toBeNull();

    rerender(<ModelView ids={{ arm: "c" }} />);
    // The error was about b, not about c.
    expect(screen.queryByRole("alert")).toBeNull();
    expect(link()).toBeNull();
    await act(async () => answers.c.fail(new Error("offline")));
    expect(screen.getByRole("alert")).toHaveTextContent("offline");

    rerender(<ModelView ids={{ arm: "a" }} />);
    expect(link()).toBeNull();
    await good("a");
    expect(link()).toHaveAttribute("href", "/api/assembly/package?arm=a");
  });
});
