import { part } from "./fixtures";
import { act, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  downloadPackage,
  fetchUrdf,
  ModelChanged,
  type PartIds,
  type UrdfResponse,
} from "../api";
import { composeModel } from "../customAssembly";
import { connectJointStates } from "../jointSocket";
import type { LiveSource, LiveState } from "../liveJoints";
import { ModelView } from "../ModelView";

vi.mock("../jointSocket", () => ({ connectJointStates: vi.fn() }));

vi.mock("../customAssembly", async (orig) => ({
  ...(await orig<typeof import("../customAssembly")>()),
  composeModel: vi.fn(async () => ({ urdf_xml: "<robot/>", mesh_base: "/meshes" })),
}));

vi.mock("../api", async (orig) => ({
  ...(await orig<typeof import("../api")>()),
  fetchUrdf: vi.fn(),
  downloadPackage: vi.fn(),
}));

interface ViewerProps {
  urdfXml: string;
  children?: ReactNode;
  live?: LiveState | null;
  source?: LiveSource;
}

// Viewer3D pulls in three.js/WebGL which jsdom cannot run; stub it.
vi.mock("../Viewer3D", () => ({
  Viewer3D: ({ urdfXml, children, live, source }: ViewerProps) => (
    <div>
      <output data-testid="live">{JSON.stringify({ live, source })}</output>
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

  it("of a turned catalog part is the package of the app, turned there", async () => {
    const parts = {
      arm: part({ id: "a", display_name: "A", category: "c" }),
      end_effector: part({ id: "t", display_name: "T", category: "c", type: "end_effector" }),
    };
    render(<ModelView ids={{ arm: "a", end_effector: "t" }} parts={parts} turns={{ t: 90 }} />);
    expect(fetchUrdf).toHaveBeenLastCalledWith(
      { arm: "a", end_effector: "t" },
      fetch,
      { end_effector: 90 },
      {}, // no offsets (#218)
    );
    await good("a+t");
    expect(link()).toHaveAttribute(
      "href",
      "/api/assembly/package?arm=a&end_effector=t&end_effector_turn=90",
    );
  });

  it("drops the old failure of a model that loads now", async () => {
    const { rerender } = render(<ModelView ids={{ arm: "a" }} />);
    await bad("a");
    rerender(<ModelView ids={{ arm: "b" }} />);
    await good("b");
    rerender(<ModelView ids={{ arm: "a" }} />);
    await good("a");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByTestId("viewer")).toHaveTextContent("a");
    expect(link()).not.toBeNull();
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

describe("a model that changes after it was shown", () => {
  const revision = (name: string, revision: string) =>
    act(async () => answers.a.ok({ urdf_xml: name, mesh_base: "/meshes", revision }));
  const click = () => act(async () => void fireEvent.click(link()!));

  it("is not downloaded until the user has seen it", async () => {
    const save = vi.mocked(downloadPackage);
    save.mockRejectedValueOnce(new ModelChanged("changed"));
    render(<ModelView ids={{ arm: "a" }} />);
    await revision("old", "r1");
    expect(link()).toHaveAttribute("href", "/api/assembly/package?arm=a&revision=r1");
    await click();
    expect(screen.getByRole("alert")).toHaveTextContent(/have changed/);
    expect(screen.getByTestId("viewer")).toHaveTextContent("old");

    fireEvent.click(screen.getByRole("button", { name: "Show the new model" }));
    expect(link()).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    await revision("new", "r2");
    expect(screen.getByTestId("viewer")).toHaveTextContent("new");
    save.mockResolvedValueOnce();
    await click();
    expect(save).toHaveBeenLastCalledWith("/api/assembly/package?arm=a&revision=r2", fetch, undefined);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("has the pose that the user set, for the sliders to start in (#219)", async () => {
    const save = vi.mocked(downloadPackage).mockResolvedValue();
    const savedPose = { current: { key: "a", pose: { joint_1: 0.5 } } };
    render(<ModelView ids={{ arm: "a" }} savedPose={savedPose} />);
    await revision("old", "r1");
    await click();
    expect(save).toHaveBeenLastCalledWith(expect.any(String), fetch, { joint_1: 0.5 });
    // The pose of another arm is not this one's.
    savedPose.current = { key: "b", pose: { joint_1: 1 } };
    await click();
    expect(save).toHaveBeenLastCalledWith(expect.any(String), fetch, undefined);
  });

  it("is something else than a model that is broken now", async () => {
    vi.mocked(downloadPackage).mockRejectedValueOnce(new Error("meshes are missing"));
    render(<ModelView ids={{ arm: "a" }} />);
    await revision("old", "r1");
    await click();
    expect(screen.getByRole("alert")).toHaveTextContent("meshes are missing");
    fireEvent.click(screen.getByRole("button", { name: "Load the model again" }));
    await bad("a");
    expect(link()).toBeNull();
    expect(screen.getByRole("alert")).toHaveTextContent("a is broken");
  });

  it("says nothing about a model that was chosen meanwhile", async () => {
    let refuse: (error: Error) => void = () => {};
    vi.mocked(downloadPackage).mockReturnValueOnce(
      new Promise((_, fail) => {
        refuse = fail;
      }),
    );
    const { rerender } = render(<ModelView ids={{ arm: "a" }} />);
    await good("a");
    await click();
    rerender(<ModelView ids={{ arm: "b" }} />);
    await act(async () => refuse(new ModelChanged("changed")));
    await good("b");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(link()).toHaveAttribute("href", "/api/assembly/package?arm=b");
  });
});

describe("the live source", () => {
  it("is chosen with a topic and a prefix, and starts empty each time", async () => {
    const close = vi.fn();
    const connect = vi.mocked(connectJointStates).mockReturnValue(close);
    const addresses = () => connect.mock.calls.map(([url]) => url.split("/ws/")[1]);
    const shown = () => JSON.parse(screen.getByTestId("live").textContent!);
    render(<ModelView ids={{ arm: "a" }} />);
    await good("a");
    expect(screen.queryByLabelText("Topic")).toBeNull();
    fireEvent.click(screen.getByLabelText("Live (ROS)"));
    expect(addresses()).toEqual(["joint_states?topic=%2Fjoint_states"]);
    const state = { joints: { a: 1 }, ages: { a: 0 }, topics: ["/cell_b/joint_states"] };
    act(() => connect.mock.calls[0][1](state));
    expect(shown().live.joints).toEqual({ a: 1 });
    expect(document.querySelector("datalist option")).toHaveValue("/cell_b/joint_states");

    // Not before it is complete.
    const topic = screen.getByLabelText("Topic");
    fireEvent.change(topic, { target: { value: "cell_b/joint_states" } });
    expect(connect).toHaveBeenCalledOnce();
    fireEvent.keyDown(topic, { key: "Enter" });
    fireEvent.blur(topic);
    expect(addresses()[1]).toBe("joint_states?topic=%2Fcell_b%2Fjoint_states");
    expect(connect).toHaveBeenCalledTimes(2);
    expect(close).toHaveBeenCalledOnce();
    expect(shown().live).toMatchObject({ joints: {}, connecting: true });

    // The prefix needs no new connection.
    fireEvent.change(screen.getByLabelText("Joint prefix"), { target: { value: "cell_b_" } });
    expect(shown().source).toEqual({ topic: "/cell_b/joint_states", prefix: "cell_b_" });
    expect(connect).toHaveBeenCalledTimes(2);
  });
});

describe("a model with a part of your own", () => {
  it("loads again when that part changes, also with the same id (#213)", async () => {
    const arm = part({ id: "ur3", display_name: "UR3", category: "ur" });
    const own = (weight_kg: number) =>
      part({
        id: "custom_hand_0001",
        display_name: "Hand",
        category: "custom",
        type: "end_effector",
        custom: true,
        specifications: { weight_kg } as never,
      });
    const ids = { arm: "ur3", end_effector: "custom_hand_0001" };
    const { rerender } = render(<ModelView ids={ids} parts={{ arm, end_effector: own(1) }} />);
    await act(async () => {});
    expect(composeModel).toHaveBeenCalledTimes(1);
    // The same parts in new objects: nothing to load.
    rerender(<ModelView ids={{ ...ids }} parts={{ arm: { ...arm }, end_effector: own(1) }} />);
    await act(async () => {});
    expect(composeModel).toHaveBeenCalledTimes(1);
    rerender(<ModelView ids={ids} parts={{ arm, end_effector: own(2) }} />);
    await act(async () => {});
    expect(composeModel).toHaveBeenCalledTimes(2);
    expect(vi.mocked(composeModel).mock.lastCall?.[0].end_effector?.specifications.weight_kg).toBe(2);
  });
});

describe("the URDF alone (#216)", () => {
  it("can be downloaded and copied as the 3D view shows it", async () => {
    const saved: string[] = [];
    URL.createObjectURL = vi.fn(() => "blob:x");
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        saved.push(this.download);
      });
    const writeText = vi.fn(async () => {});
    Object.assign(navigator, { clipboard: { writeText } });
    render(<ModelView ids={{ arm: "a" }} />);
    const urdf = '<robot name="ur3_robotiq"><link name="world"/></robot>';
    await act(async () => answers.a.ok({ urdf_xml: urdf, mesh_base: "/meshes" }));
    fireEvent.click(screen.getByRole("button", { name: /download urdf/i }));
    expect(saved).toEqual(["ur3_robotiq.urdf"]);
    fireEvent.click(screen.getByRole("button", { name: /copy urdf/i }));
    expect(writeText).toHaveBeenCalledWith(urdf);
    expect(screen.getByRole("button", { name: /urdf with meshes/i })).toBeInTheDocument();
    click.mockRestore();
  });
});
