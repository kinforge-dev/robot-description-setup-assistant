import { brand, part } from "./fixtures";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { MutableRefObject, ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchCategories,
  fetchUrdf,
  filterRobots,
  filterRobotsPage,
  type CategoryInfo,
  type RobotConfig,
} from "../api";
import { App } from "../App";
import { forgetCatalog } from "../catalogStore";
import type { SavedPose } from "../pose";

vi.mock("../api", async (orig) => {
  const actual = await orig<typeof import("../api")>();
  return {
    ...actual,
    fetchCategories: vi.fn(),
    filterRobots: vi.fn(),
    filterRobotsPage: vi.fn(),
    fetchUrdf: vi.fn(),
  };
});

interface ViewerStubProps {
  urdfXml: string;
  children?: ReactNode;
  poseKey?: string;
  savedPose?: MutableRefObject<SavedPose | null>;
}

// Viewer3D pulls in three.js/WebGL which jsdom cannot run; stub it.
vi.mock("../Viewer3D", () => ({
  Viewer3D: ({ urdfXml, children, poseKey, savedPose }: ViewerStubProps) => (
    <div data-testid="viewer">
      {urdfXml.length} chars {children}
      <output data-testid="pose">
        {savedPose?.current?.key === poseKey
          ? JSON.stringify(savedPose?.current?.pose ?? null)
          : "null"}
      </output>
      <button
        type="button"
        onClick={() => {
          if (savedPose) savedPose.current = { key: poseKey, pose: { joint_1: 0.5 } };
        }}
      >
        Move
      </button>
    </div>
  ),
}));

vi.mock("../jointSocket", () => ({
  connectJointStates: vi.fn(() => vi.fn()),
}));

const robots = [
  part({ id: "ur3", display_name: "UR3", category: "universal_robots" }),
  part({ id: "ur5", display_name: "UR5", category: "universal_robots" }),
];

function enterCatalog() {
  fireEvent.click(screen.getByRole("button", { name: /browse robots/i }));
}

// Each test has a catalog of its own (#211), and starts at an address without a #.
beforeEach(() => {
  forgetCatalog();
  window.history.replaceState(null, "", "/");
});

describe("App", () => {
  it("renders the catalog on load", async () => {
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: robots.length });
    vi.mocked(fetchCategories).mockResolvedValue([
      brand({ id: "universal_robots", display_name: "Universal Robots", types: ["arm"] }),
    ]);

    render(<App />);
    enterCatalog();

    await waitFor(() => expect(screen.getByText("UR3")).toBeInTheDocument());
    expect(screen.getByText("2 results")).toBeInTheDocument();
  });

  it("loads the viewer when a robot is selected", async () => {
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: robots.length });
    vi.mocked(fetchCategories).mockResolvedValue([]);
    vi.mocked(fetchUrdf).mockResolvedValue({
      urdf_xml: "<robot/>",
      mesh_base: "/meshes",
    });

    render(<App />);
    enterCatalog();
    await waitFor(() => expect(screen.getByText("UR3")).toBeInTheDocument());

    fireEvent.click(screen.getByText("UR3"));

    await waitFor(() => expect(screen.getByTestId("viewer")).toBeInTheDocument());
    expect(fetchUrdf).toHaveBeenCalledWith({ arm: "ur3" });
  });

  it("shows a viewer error without killing the app when urdf fails", async () => {
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: robots.length });
    vi.mocked(fetchCategories).mockResolvedValue([]);
    vi.mocked(fetchUrdf).mockRejectedValue(new Error("500"));

    render(<App />);
    enterCatalog();
    await waitFor(() => expect(screen.getByText("UR3")).toBeInTheDocument());
    fireEvent.click(screen.getByText("UR3"));

    await waitFor(() =>
      expect(screen.getByText(/could not load/i)).toBeInTheDocument(),
    );
    // The rest of the app is still mounted (not replaced by a fatal error).
    expect(screen.getByText("2 results")).toBeInTheDocument();
  });

  it("closes the viewer modal via the close button", async () => {
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: robots.length });
    vi.mocked(fetchCategories).mockResolvedValue([]);
    vi.mocked(fetchUrdf).mockResolvedValue({
      urdf_xml: "<robot/>",
      mesh_base: "/meshes",
    });

    render(<App />);
    enterCatalog();
    await waitFor(() => expect(screen.getByText("UR3")).toBeInTheDocument());
    fireEvent.click(screen.getByText("UR3"));
    await waitFor(() => expect(screen.getByTestId("viewer")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: /close viewer/i }));
    expect(screen.queryByTestId("viewer")).not.toBeInTheDocument();
  });

  it("searches once typing pauses, not for every letter (#200)", async () => {
    vi.mocked(fetchCategories).mockResolvedValue([]);
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: robots.length });
    render(<App />);
    enterCatalog();
    await waitFor(() => expect(screen.getByText("UR5")).toBeInTheDocument());
    const box = screen.getByPlaceholderText("Search robots...");
    for (const text of ["u", "ur", "ur3"]) fireEvent.change(box, { target: { value: text } });

    await waitFor(() =>
      expect(filterRobotsPage).toHaveBeenCalledWith({ search_text: "ur3" }, 0, 48),
    );
    const searched = vi.mocked(filterRobotsPage).mock.calls.map(([f]) => f.search_text);
    expect(searched).not.toContain("u");
    expect(searched).not.toContain("ur");
  });

  it("re-queries the catalog when a filter changes", async () => {
    vi.mocked(fetchCategories).mockResolvedValue([]);
    vi.mocked(filterRobotsPage).mockImplementation(async (f) =>
      f.search_text === "ur3"
        ? { items: [robots[0]], total: 1 }
        : { items: robots, total: robots.length },
    );

    render(<App />);
    enterCatalog();
    await waitFor(() => expect(screen.getByText("UR5")).toBeInTheDocument());

    fireEvent.change(screen.getByPlaceholderText("Search robots..."), {
      target: { value: "ur3" },
    });

    await waitFor(() =>
      expect(filterRobotsPage).toHaveBeenCalledWith(
        { search_text: "ur3" },
        0,
        48,
      ),
    );
    await waitFor(() => expect(screen.queryByText("UR5")).not.toBeInTheDocument());
  });

  it("opens a live joint socket when Live is toggled on", async () => {
    const { connectJointStates } = await import("../jointSocket");
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: robots.length });
    vi.mocked(fetchCategories).mockResolvedValue([]);
    vi.mocked(fetchUrdf).mockResolvedValue({
      urdf_xml: "<robot/>",
      mesh_base: "/meshes",
    });

    render(<App />);
    enterCatalog();
    await waitFor(() => expect(screen.getByText("UR3")).toBeInTheDocument());
    fireEvent.click(screen.getByText("UR3"));
    await waitFor(() => expect(screen.getByTestId("viewer")).toBeInTheDocument());

    fireEvent.click(screen.getByLabelText("Live (ROS)"));
    expect(connectJointStates).toHaveBeenCalled();
  });

  it("takes a robot from the catalog into the assembly builder", async () => {
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: robots.length });
    vi.mocked(filterRobots).mockResolvedValue([]);
    vi.mocked(fetchCategories).mockResolvedValue([]);
    vi.mocked(fetchUrdf).mockResolvedValue({
      urdf_xml: "<robot/>",
      mesh_base: "/meshes",
    });

    render(<App />);
    enterCatalog();
    fireEvent.click(await screen.findByText("UR3"));
    fireEvent.click(screen.getByRole("button", { name: /use in assembly/i }));

    expect(await screen.findByRole("tab", { name: "Arm UR3" })).toBeInTheDocument();
    expect(await screen.findByTestId("viewer")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("keeps the filters while the assembly builder is open", async () => {
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: robots.length });
    vi.mocked(filterRobots).mockResolvedValue([]);
    vi.mocked(fetchCategories).mockResolvedValue([]);

    render(<App />);
    enterCatalog();
    fireEvent.change(screen.getByPlaceholderText("Search robots..."), {
      target: { value: "ur3" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Assembly Builder" }));
    fireEvent.click(screen.getByRole("button", { name: "Catalog" }));
    expect(screen.getByPlaceholderText("Search robots...")).toHaveValue("ur3");
  });

  it("opens Robot Doctor from the header and keeps it in the address (#311)", async () => {
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: robots.length });
    vi.mocked(fetchCategories).mockResolvedValue([]);

    render(<App />);
    enterCatalog();
    fireEvent.click(screen.getByRole("button", { name: "Robot Doctor" }));
    expect(screen.getByRole("heading", { name: "Robot Doctor" })).toBeInTheDocument();
    expect(screen.getByLabelText("Robot description")).toBeInTheDocument();
    await waitFor(() => expect(window.location.hash).toBe("#/doctor"));
  });

  it("opens Recorded path from the header and keeps it in the address (#330)", async () => {
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: robots.length });
    vi.mocked(fetchCategories).mockResolvedValue([]);

    render(<App />);
    enterCatalog();
    fireEvent.click(screen.getByRole("button", { name: "Recorded Path" }));
    expect(await screen.findByRole("heading", { name: "Recorded path" })).toBeInTheDocument();
    expect(screen.getByLabelText("Observations")).toBeInTheDocument();
    await waitFor(() => expect(window.location.hash).toBe("#/track"));
  });

  it("toggles dark mode on the document", async () => {
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: robots.length });
    vi.mocked(fetchCategories).mockResolvedValue([]);

    render(<App />);
    enterCatalog();
    await waitFor(() => expect(screen.getByText("UR3")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: /toggle dark mode/i }));
    expect(document.documentElement.dataset.theme).toBe("dark");

    fireEvent.click(screen.getByRole("button", { name: /toggle dark mode/i }));
    expect(document.documentElement.dataset.theme).toBe("light");
  });
});

describe("the assembly draft", () => {
  const lists: Record<string, RobotConfig[]> = {
    arm: robots.map((r) => ({ ...r, type: "arm" })),
    end_effector: [
      part({ id: "grip", display_name: "Grip", category: "grippers", type: "end_effector" }),
    ],
    base: [part({ id: "table", display_name: "Table", category: "bases", type: "base" })],
  };

  beforeEach(() => {
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: lists.arm, total: 2 });
    vi.mocked(filterRobots).mockImplementation(async (f) => lists[f?.type ?? ""] ?? []);
    vi.mocked(fetchCategories).mockResolvedValue([]);
    vi.mocked(fetchUrdf).mockResolvedValue({ urdf_xml: "<robot/>", mesh_base: "/meshes" });
  });

  const page = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
  const pick = async (tab: RegExp, part: string) => {
    fireEvent.click(screen.getByRole("tab", { name: tab }));
    fireEvent.click(await screen.findByRole("button", { name: part }));
  };
  const build = async () => {
    render(<App />);
    page("Build an assembly");
    await pick(/^Arm/, "UR3");
    await pick(/^End-effector/, "Grip");
    await pick(/^Base/, "Table");
    await screen.findByRole("link", { name: /download/i });
    fireEvent.click(screen.getByRole("button", { name: "Move" }));
  };
  const expectDraft = async (arm: string, pose: string) => {
    expect(await screen.findByRole("link", { name: /download/i })).toHaveAttribute(
      "href",
      `/api/assembly/package?arm=${arm}&end_effector=grip&base=table`,
    );
    expect(screen.getByTestId("pose")).toHaveTextContent(pose);
    expect(screen.getByRole("tab", { name: "End-effector Grip" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Base Table" })).toBeInTheDocument();
  };

  it("comes back whole after a look at the catalog and another robot", async () => {
    await build();
    page("Catalog");
    expect(screen.queryByTestId("viewer")).toBeNull(); // no hidden 3D view
    fireEvent.click(await screen.findByText("UR5"));
    await screen.findByTestId("viewer");
    fireEvent.click(screen.getByRole("button", { name: "Move" })); // has its own pose
    fireEvent.click(screen.getByRole("button", { name: /close viewer/i }));
    page("Assembly Builder");
    await expectDraft("ur3", '{"joint_1":0.5}');
  });

  it("comes back from the start screen too", async () => {
    await build();
    page("Home");
    page("Build an assembly");
    await expectDraft("ur3", '{"joint_1":0.5}');
  });

  const reload = () => {
    window.dispatchEvent(new Event("pagehide")); // the browser, as the page goes
    cleanup();
    forgetCatalog(); // a new page asks again
    render(<App />);
  };

  it("comes back whole after a reload of the page", async () => {
    await build();
    reload();
    await expectDraft("ur3", '{"joint_1":0.5}');
  });

  it("takes the parts from the catalog of now after a reload, not as they were saved (#190)", async () => {
    await build();
    const old = lists.end_effector;
    lists.end_effector = [
      part({ id: "grip", display_name: "Grip Mk2", category: "grippers", type: "end_effector" }),
    ];
    lists.base = [];
    try {
      reload();
      expect(await screen.findByRole("tab", { name: "End-effector Grip Mk2" })).toBeInTheDocument();
      expect(screen.queryByRole("tab", { name: "Base Table" })).toBeNull(); // no longer there
    } finally {
      lists.end_effector = old;
      lists.base = [part({ id: "table", display_name: "Table", category: "bases", type: "base" })];
    }
  });

  it("keeps the turns of the parts over a reload", async () => {
    await build();
    page("Turn Grip by +90°");
    reload();
    expect(
      await screen.findByRole("spinbutton", {
        name: "Turn of Grip about the flange, in degrees",
      }),
    ).toHaveValue(90);
  });

  it("starts at the start screen in a new tab", async () => {
    await build();
    cleanup();
    sessionStorage.clear(); // a new tab has its own
    window.history.replaceState(null, "", "/"); // and the bare address, not a link
    render(<App />);
    expect(screen.getByRole("button", { name: "Build an assembly" })).toBeInTheDocument();
  });

  it("closes the live connection when the page changes", async () => {
    const { connectJointStates } = await import("../jointSocket");
    const close = vi.fn();
    vi.mocked(connectJointStates).mockReturnValue(close);
    await build();
    fireEvent.click(screen.getByLabelText("Live (ROS)"));
    expect(close).not.toHaveBeenCalled();
    page("Catalog");
    expect(close).toHaveBeenCalledOnce();
  });

  it("gets another arm without the pose of the last one", async () => {
    await build();
    page("Catalog");
    fireEvent.click(await screen.findByText("UR5"));
    fireEvent.click(await screen.findByRole("button", { name: /use in assembly/i }));
    await expectDraft("ur5", "null");
    // Also when the first arm comes back.
    await pick(/^Arm/, "UR3");
    await expectDraft("ur3", "null");
  });

  it("can be without an arm", async () => {
    render(<App />);
    page("Build an assembly");
    await pick(/^Base/, "Table");
    page("Catalog");
    page("Assembly Builder");
    expect(await screen.findByRole("tab", { name: "Base Table" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Arm Required" })).toBeInTheDocument();
  });

  it("stays cleared", async () => {
    await build();
    page("Clear assembly");
    page("Catalog");
    page("Assembly Builder");
    for (const name of ["Arm Required", "End-effector Optional", "Base Optional"]) {
      expect(screen.getByRole("tab", { name })).toBeInTheDocument();
    }
    await pick(/^Arm/, "UR3");
    expect(await screen.findByTestId("pose")).toHaveTextContent("null");
  });
});

describe("the filters and the kind of part", () => {
  const catalog: RobotConfig[] = [
    ...Array.from({ length: 60 }, (_, n) =>
      part({ id: `kr${n}`, display_name: `KR ${n}`, category: "kuka", type: "arm" }),
    ),
    part({ id: "grip", display_name: "Grip", category: "robotiq", type: "end_effector" }),
    part({ id: "table", display_name: "Table", category: "bases", type: "base" }),
  ];

  beforeEach(() => {
    vi.mocked(fetchCategories).mockResolvedValue([
      brand({ id: "kuka", display_name: "KUKA", types: ["arm"] }),
      brand({ id: "robotiq", display_name: "Robotiq", types: ["end_effector"] }),
      brand({ id: "bases", display_name: "Bases", types: ["base"] }),
    ]);
    // Like the server: a gripper has no axes, and only the arms are KUKA.
    vi.mocked(filterRobotsPage).mockReset();
    vi.mocked(filterRobotsPage).mockImplementation(async (f, offset, limit) => {
      const found = catalog.filter(
        (r) =>
          (!f.type || r.type === f.type) &&
          (!f.category || r.category === f.category) &&
          (!f.degrees_of_freedom || r.type === "arm") &&
          (!f.search_text || r.id.includes(f.search_text)),
      );
      return { items: found.slice(offset, offset + limit), total: found.length };
    });
  });

  const tab = (name: string) => fireEvent.click(screen.getByRole("tab", { name }));
  const count = (text: string | RegExp) => screen.findByText(text);

  it("does not hide the grippers behind a filter for arms", async () => {
    render(<App />);
    enterCatalog();
    fireEvent.click(await screen.findByRole("button", { name: "KUKA" }));
    fireEvent.click(screen.getByRole("button", { name: "6" }));
    await count("Showing 48 of 60");

    tab("End-effectors");
    expect(await screen.findByText("Grip")).toBeInTheDocument();
    tab("Bases");
    expect(await screen.findByText("Table")).toBeInTheDocument();

    // Back on the arms, the filters are still there and in view.
    tab("Arms");
    await count("Showing 48 of 60");
    expect(screen.getByRole("button", { name: "KUKA" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "6" })).toHaveAttribute("aria-pressed", "true");
    expect(filterRobotsPage).toHaveBeenLastCalledWith(
      { type: "arm", category: "kuka", degrees_of_freedom: 6 },
      0,
      48,
    );
    tab("All");
    await count("Showing 48 of 60");
  });

  it("forgets the filters once they are cleared", async () => {
    render(<App />);
    enterCatalog();
    fireEvent.click(await screen.findByRole("button", { name: "KUKA" }));
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    await count("Showing 48 of 62");
    tab("Bases");
    expect(await screen.findByText("Table")).toBeInTheDocument();
  });

  it("says so when really nothing matches", async () => {
    render(<App />);
    enterCatalog();
    tab("Bases");
    fireEvent.change(screen.getByPlaceholderText("Search robots..."), {
      target: { value: "kr" },
    });
    expect(await screen.findByText(/no robots match/i)).toBeInTheDocument();
    expect(vi.mocked(filterRobotsPage).mock.lastCall?.[0]).toEqual({
      type: "base",
      search_text: "kr",
    });
  });

  it("starts at the first page, also when more is asked for meanwhile", async () => {
    render(<App />);
    enterCatalog();
    fireEvent.click(await screen.findByRole("button", { name: "Load more" }));
    await count("62 results");
    tab("Arms");
    await count("Showing 48 of 60");
    tab("All");
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    await count("Showing 48 of 62");
    expect(vi.mocked(filterRobotsPage).mock.lastCall).toEqual([{}, 0, 48]);
  });
});

describe("a catalog that does not load", () => {
  it("can be tried again", async () => {
    vi.mocked(fetchCategories).mockReset().mockRejectedValue(new Error("503"));
    vi.mocked(filterRobotsPage).mockReset().mockRejectedValue(new Error("503"));
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: /browse robots/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("503");

    vi.mocked(filterRobotsPage).mockResolvedValue({ items: robots, total: 2 });
    vi.mocked(fetchCategories).mockResolvedValue([
      brand({ id: "universal_robots", display_name: "Universal Robots", types: ["arm"] }),
    ]);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("UR3")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    // The brands too, which failed with it.
    expect(
      await screen.findByRole("button", { name: "Universal Robots" }),
    ).toBeInTheDocument();
  });
});

describe("brands that do not load", () => {
  const brands: CategoryInfo[] = [
    brand({ id: "kuka", display_name: "KUKA", types: ["arm"] }),
    brand({ id: "ur", display_name: "Universal Robots", types: ["arm"] }),
  ];
  /** Requests that the test answers when and in the order it wants. */
  function deferred<T>() {
    let ok: (value: T) => void = () => {};
    let fail: (error: Error) => void = () => {};
    const promise = new Promise<T>((resolve, reject) => {
      ok = resolve;
      fail = reject;
    });
    return {
      promise,
      ok: (value: T) => act(async () => ok(value)),
      fail: () => act(async () => fail(new Error("503"))),
    };
  }
  const list = { items: robots, total: 60 };
  const again = () => screen.getByRole("button", { name: "Load the brands again" });
  const expectOnlyBrandsMissing = () => {
    expect(screen.getByRole("alert")).toHaveTextContent(/brands could not be loaded.*503/);
    expect(screen.getByText("UR3")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load more" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Brand" })).toHaveTextContent(/not available/i);
  };

  it.each(["brands", "list"])("leave the robots in view when the %s answer first", async (first) => {
    const [brand, robotList] = [deferred<CategoryInfo[]>(), deferred<typeof list>()];
    vi.mocked(fetchCategories).mockReset().mockReturnValueOnce(brand.promise);
    vi.mocked(filterRobotsPage).mockReset().mockReturnValue(robotList.promise);
    render(<App />);
    enterCatalog();
    if (first === "brands") await brand.fail();
    await robotList.ok(list);
    if (first === "list") await brand.fail();
    expectOnlyBrandsMissing();

    // A new list does not hide it.
    fireEvent.change(screen.getByPlaceholderText("Search robots..."), {
      target: { value: "ur" },
    });
    await waitFor(() =>
      expect(filterRobotsPage).toHaveBeenLastCalledWith({ search_text: "ur" }, 0, 48),
    );
    expectOnlyBrandsMissing();

    vi.mocked(fetchCategories).mockResolvedValueOnce(brands);
    vi.mocked(filterRobotsPage).mockClear();
    fireEvent.click(again());
    fireEvent.click(await screen.findByRole("button", { name: "KUKA" }));
    expect(screen.queryByRole("alert")).toBeNull();
    // Only the brand was added to the filter.
    expect(vi.mocked(filterRobotsPage).mock.calls.map(([filter]) => filter)).toEqual([
      { search_text: "ur", category: "kuka" },
    ]);
  });

  it("are not lost to an older request that fails late", async () => {
    const [first, slow, quick] = [1, 2, 3].map(() => deferred<CategoryInfo[]>());
    vi.mocked(fetchCategories)
      .mockReset()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(slow.promise)
      .mockReturnValueOnce(quick.promise);
    vi.mocked(filterRobotsPage).mockReset().mockResolvedValue(list);
    render(<App />);
    enterCatalog();
    await first.fail();
    fireEvent.click(again());
    fireEvent.click(again());
    await quick.ok(brands);
    await slow.fail();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("button", { name: "KUKA" })).toBeInTheDocument();
  });

  it("are something else than a list that does not load", async () => {
    vi.mocked(fetchCategories).mockReset().mockResolvedValue(brands);
    vi.mocked(filterRobotsPage).mockReset().mockRejectedValueOnce(new Error("500"));
    render(<App />);
    enterCatalog();
    expect(await screen.findByRole("alert")).toHaveTextContent(/catalog could not be loaded.*500/);
    expect(await screen.findByRole("button", { name: "KUKA" })).toBeInTheDocument();
    vi.mocked(filterRobotsPage).mockResolvedValue(list);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("UR3")).toBeInTheDocument();
    expect(fetchCategories).toHaveBeenCalledOnce();
  });
});

describe("links to what the page shows (#214)", () => {
  const lists: Record<string, RobotConfig[]> = {
    arm: robots.map((r) => ({ ...r, type: "arm" })),
    end_effector: [
      part({ id: "grip", display_name: "Grip", category: "grippers", type: "end_effector" }),
    ],
    base: [],
  };

  beforeEach(() => {
    sessionStorage.clear();
    vi.mocked(filterRobotsPage).mockResolvedValue({ items: lists.arm, total: 2 });
    vi.mocked(filterRobots).mockImplementation(async (f) => lists[f?.type ?? ""] ?? []);
    vi.mocked(fetchCategories).mockResolvedValue([]);
    vi.mocked(fetchUrdf).mockResolvedValue({ urdf_xml: "<robot/>", mesh_base: "/meshes" });
  });

  const back = (hash: string) =>
    act(() => {
      window.history.replaceState(null, "", hash);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });

  it("puts the robot and the filters in the address, and Back closes the robot", async () => {
    render(<App />);
    enterCatalog();
    await screen.findByText("UR3");
    expect(window.location.hash).toBe("#/catalog");
    fireEvent.click(screen.getByRole("tab", { name: "Arms" }));
    expect(window.location.hash).toBe("#/catalog?type=arm");
    const before = window.history.length;
    fireEvent.click(screen.getByText("UR3"));
    await screen.findByTestId("viewer");
    expect(window.location.hash).toBe("#/robot/ur3?type=arm");
    expect(window.history.length).toBe(before + 1); // a step that Back undoes
    back("#/catalog?type=arm");
    expect(screen.queryByTestId("viewer")).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Arms" })).toHaveAttribute("aria-selected", "true");
  });

  it("opens the robot of a link in a new tab", async () => {
    window.history.replaceState(null, "", "#/robot/ur5?q=ur");
    render(<App />);
    await screen.findByTestId("viewer");
    expect(fetchUrdf).toHaveBeenCalledWith({ arm: "ur5" });
    expect(screen.getByRole("searchbox", { name: "Search robots" })).toHaveValue("ur");
  });

  it("builds the assembly of a link, with its turns", async () => {
    window.history.replaceState(null, "", "#/build?arm=ur3&end_effector=grip&turn.grip=90");
    render(<App />);
    expect(await screen.findByRole("tab", { name: "End-effector Grip" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Arm UR3" })).toBeInTheDocument();
    expect(screen.getByLabelText(/Turn of Grip/)).toHaveValue(90);
    expect(window.location.hash).toBe("#/build?arm=ur3&end_effector=grip&turn.grip=90");
  });

  it("copies the link of the page", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<App />);
    enterCatalog();
    await screen.findByText("UR3");
    fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
    expect(writeText).toHaveBeenCalledWith(window.location.href);
    expect(window.location.href).toMatch(/#\/catalog$/);
    expect(await screen.findByText("Link copied")).toBeInTheDocument();
  });
});
