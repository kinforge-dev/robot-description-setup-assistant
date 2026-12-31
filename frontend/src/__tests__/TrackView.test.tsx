import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import * as THREE from "three";
import { beforeEach, describe, expect, it, vi } from "vitest";
import urdf from "../trackExample/arm.urdf?raw";
import example from "../trackExample/track.json?raw";
import { TrackReport, TrackView } from "../TrackView";
import { estimateText, listed, nearest, parseTrack, redacted, TrackError, type Track } from "../trackModel";
import { buildScene, loadArm, runs, vectorEnd } from "../trackScene";

// jsdom has no WebGL: a stage that keeps the scene.
const stages: { scene: THREE.Scene; fit: ReturnType<typeof vi.fn> }[] = [];
vi.mock("../stage", () => ({
  createStage: () => {
    const stage = {
      scene: new THREE.Scene(),
      canvas: document.createElement("canvas"),
      camera: new THREE.PerspectiveCamera(),
      redraw: vi.fn(),
      fit: vi.fn(),
      showGrid: vi.fn(),
      dispose: vi.fn(),
    };
    stages.push(stage);
    return stage;
  },
}));

const track = (): Track => parseTrack(example);

beforeEach(() => {
  stages.length = 0;
  URL.createObjectURL = vi.fn(() => "blob:track");
  URL.revokeObjectURL = vi.fn();
});

describe("the result", () => {
  it("is read only if it is a tcp-track of version 1", () => {
    expect(track().samples.length).toBeGreaterThan(100);
    expect(() => parseTrack("{")).toThrow(TrackError);
    expect(() => parseTrack('{"schema":"rdsa.model-diff","version":"1.0"}')).toThrow(/not a recorded-path/);
    expect(() => parseTrack(JSON.stringify({ ...track(), version: "2.0" }))).toThrow(/Version 2.0/);
  });

  it("lists the worst first, and filters by set and outliers", () => {
    const t = track();
    const worst = listed(t.samples, "worst", "all");
    expect(worst[0].index).toBe(t.position!.worst);
    expect(listed(t.samples, "time", "outliers").every((s) => s.outlier)).toBe(true);
    expect(listed(t.samples, "time", "holdout").every((s) => s.set === "holdout")).toBe(true);
    expect(nearest(t.samples, t.samples[5].t)?.t).toBe(t.samples[5].t);
  });

  it("says each estimate in millimetres with its interval", () => {
    const tool = track().hypotheses.find((h) => h.id === "tool_offset")!;
    expect(estimateText(tool)).toMatch(/^\(\d\.\d\d, -1\d\.\d\d, -?0\.\d\d\) mm, 1[45]\.\d\d mm ± 0\.\d\d mm$/);
    expect(tool.estimate.norm_m as number).toBeCloseTo(0.015, 3);
  });

  it("drops every recorded value when redacted", () => {
    const shared = JSON.stringify(redacted(track()));
    expect(shared).not.toContain(String(track().samples[0].observed.xyz[0]));
    expect(JSON.parse(shared).samples).toEqual([]);
  });
});

describe("the scene", () => {
  it("draws one line per recording and the residuals at a chosen scale", () => {
    const t = track();
    const scene = buildScene(t, loadArm(urdf));
    expect(runs(t.samples).map((r) => r[0].set)).toEqual(["fit", "holdout"]);
    expect(scene.root.getObjectByName("predicted fit")).toBeTruthy();
    expect(scene.root.getObjectByName("observed holdout")).toBeTruthy();
    const s = t.samples[3];
    scene.update(s, 10);
    const vectors = scene.root.getObjectByName("residuals") as THREE.LineSegments;
    const at = vectors.geometry.getAttribute("position");
    const end = vectorEnd(s, 10);
    expect(at.getX(7)).toBeCloseTo(end[0], 5);
    expect(at.getZ(7)).toBeCloseTo(end[2], 5);
    expect(scene.root.getObjectByName("selected predicted")!.visible).toBe(true);
    scene.dispose();
  });

  it("poses the arm at the chosen sample, so its tool is at the predicted point", () => {
    const t = track();
    const robot = loadArm(urdf);
    const scene = buildScene(t, robot);
    const s = t.samples[40];
    scene.update(s, 1);
    scene.root.updateMatrixWorld(true);
    const inverse = scene.root.matrixWorld.clone().invert();
    const tool = robot.links.tool0.getWorldPosition(new THREE.Vector3()).applyMatrix4(inverse);
    expect(tool.x).toBeCloseTo(s.predicted.xyz[0], 6);
    expect(tool.y).toBeCloseTo(s.predicted.xyz[1], 6);
    expect(tool.z).toBeCloseTo(s.predicted.xyz[2], 6);
    scene.dispose();
  });

  it("refuses what is not a URDF", () => {
    expect(() => loadArm("<html></html>")).toThrow(/not a URDF/);
  });
});

describe("the page", () => {
  it("shows the conclusion, the badge, the causes and a draft that is not applied", () => {
    render(<TrackReport track={track()} robot={loadArm(urdf)} />);
    expect(screen.getByText(/Position: Cause found\./)).toBeTruthy();
    expect(screen.getByText("Not independently verified")).toBeTruthy();
    const causes = screen.getByRole("table", { name: "Possible causes" });
    const supported = within(causes).getByText("supported").closest("tr")!;
    expect(supported.textContent).toMatch(/Tool offset/);
    expect(screen.getByText(/Draft correction, not applied/)).toBeTruthy();
    expect(screen.getByText(/needs an engineer's review/)).toBeTruthy();
    expect(stages[0].fit).toHaveBeenCalled();
  });

  it("starts at the worst sample, the outlier, and follows a choice in the table and the plot", () => {
    const t = track();
    render(<TrackReport track={t} robot={null} />);
    const chosen = screen.getByLabelText("Chosen sample");
    expect(chosen.textContent).toContain(`#${t.position!.worst}, row`);
    expect(t.samples[t.position!.worst].outlier).toBe(true);
    const table = screen.getByRole("table", { name: "Samples" });
    fireEvent.change(screen.getByLabelText(/Order/), { target: { value: "time" } });
    fireEvent.click(within(table).getByRole("button", { name: "#2" }));
    expect(screen.getByLabelText("Chosen sample").textContent).toContain("#2, row 3");
    fireEvent.keyDown(within(table).getByRole("button", { name: "#2" }), { key: "ArrowDown" });
    expect(screen.getByLabelText("Chosen sample").textContent).toContain("#3, row 4");
    const plot = screen.getByRole("img", { name: /Position residual/ });
    plot.getBoundingClientRect = () => ({ left: 0, width: 640, top: 0, height: 150 }) as DOMRect;
    fireEvent.click(plot, { clientX: 30 });
    expect(screen.getByLabelText("Chosen sample").textContent).toContain("#0, row 1");
    fireEvent.click(screen.getByRole("button", { name: "x" }));
    expect(screen.getByRole("img", { name: /Predicted and observed x/ })).toBeTruthy();
  });

  it("keeps timing, frame and evidence warnings apart", () => {
    const t = track();
    const warned: Track = {
      ...t,
      warnings: {
        timing: [{ code: "TRACK_CLOCK_OFFSET", message: "stamped late" }],
        frames: [],
        evidence: [{ code: "TRACK_CONTROLLER_DERIVED", message: "the controller's own" }],
      },
    };
    render(<TrackReport track={warned} robot={null} />);
    const timing = screen.getByRole("heading", { name: /^Timing/ }).parentElement!;
    expect(timing.textContent).toContain("TRACK_CLOCK_OFFSET");
    expect(timing.textContent).not.toContain("TRACK_CONTROLLER_DERIVED");
    const frames = screen.getByRole("heading", { name: /^Frames/ }).parentElement!;
    expect(frames.textContent).toContain("None.");
  });

  it("says a redacted result has no values, and an unaligned one earns no badge", () => {
    const t = track();
    render(
      <TrackReport
        track={{ ...redacted(t), independent: false, conclusion: { position: "unaligned" }, explanation: { position: "not aligned" } }}
        robot={null}
      />,
    );
    expect(screen.getByText(/redacted: it has statistics but no recorded value/)).toBeTruthy();
    expect(screen.getByText(/Position: Not aligned\./)).toBeTruthy();
    expect(screen.queryByTestId("track-stage")).toBeNull();
  });

  it("opens the example, and posts the chosen files to the server only", async () => {
    render(<TrackView />);
    fireEvent.click(screen.getByRole("button", { name: "Show the example" }));
    await waitFor(() => expect(screen.getByText(/Position: Cause found\./)).toBeTruthy());

    const fetched = vi.fn(async () => new Response(example, { status: 200 }));
    vi.stubGlobal("fetch", fetched);
    const file = (name: string, text: string) => new File([text], name);
    const drop = (label: string, f: File) =>
      fireEvent.change(screen.getByLabelText(label), { target: { files: [f] } });
    drop("Model", file("arm.urdf", urdf));
    drop("Mapping", file("map.json", '{"joints":{}}'));
    drop("Joint states", file("j.csv", "time,J1\n0,0\n"));
    drop("Observations", file("o.csv", "time,x,y,z\n0,0,0,0\n"));
    fireEvent.click(screen.getByRole("button", { name: "Compare" }));
    await waitFor(() => expect(fetched).toHaveBeenCalledTimes(1));
    const [address, init] = fetched.mock.calls[0] as unknown as [string, RequestInit];
    expect(address).toBe("/api/track");
    const body = JSON.parse(String(init.body));
    expect(body.joints_csv).toContain("J1");
    expect(body.tolerance).toEqual({ position_m: 0.001, angle_rad: 0.005 });
    vi.unstubAllGlobals();
  });

  it("shows what the server asks", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ detail: { diagnostics: [{ code: "CLARIFICATION_ORIGIN", message: "where the observed poses come from is not said" }] } }), { status: 422 }),
      ),
    );
    render(<TrackView />);
    const file = (name: string, text: string) => new File([text], name);
    for (const [label, f] of [["Model", file("a.urdf", urdf)], ["Mapping", file("m.json", "{}")], ["Joint states", file("j.csv", "t\n")], ["Observations", file("o.csv", "t\n")]] as const)
      fireEvent.change(screen.getByLabelText(label), { target: { files: [f] } });
    fireEvent.click(screen.getByRole("button", { name: "Compare" }));
    expect((await screen.findByRole("alert")).textContent).toContain("CLARIFICATION_ORIGIN");
    vi.unstubAllGlobals();
  });
});
