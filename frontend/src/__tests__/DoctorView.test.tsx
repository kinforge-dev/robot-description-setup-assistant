import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DoctorView } from "../DoctorView";
import {
  diagnoseFile,
  fetchGuidance,
  shownFindings,
  uploadName,
  type DoctorReport,
} from "../doctor";
import report from "./doctorReport.json";
import matrices from "./readinessMatrix.json";
import type { ReadinessMatrix } from "../readiness";
import guidance from "./guidanceEntry.json";

// The report of rdsa/test/fixtures/doctor/doctor_broken_arm, written by rdsa/test/test_doctor.py.
const BROKEN = report as unknown as DoctorReport;
// Its readiness matrices per target, written by rdsa/test/test_readiness.py.
const MATRICES = matrices as unknown as Record<"ros2_description" | "mjcf", ReadinessMatrix>;

const answer = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("doctor", () => {
  it("takes only plain .urdf and .zip names", () => {
    expect(uploadName("arm.urdf")).toBe("arm.urdf");
    expect(uploadName("My Robot.ZIP")).toBe("My Robot.zip");
    expect(uploadName("../../etc/x.urdf")).toBe("etc_x.urdf");
    expect(uploadName("arm.xacro")).toBeNull();
  });

  it("posts the file and returns the report", async () => {
    const fetchImpl = vi.fn(async () => answer(BROKEN));
    const file = new File(["x"], "broken.zip");
    const got = await diagnoseFile(file, "urdf/arm.urdf", fetchImpl as unknown as typeof fetch);
    expect(got.status).toBe("fail");
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/doctor?name=broken.zip&entry=urdf%2Farm.urdf");
    expect(init.method).toBe("POST");
    expect(init.body).toBe(file);
  });

  it("says what the server refused", async () => {
    const fetchImpl = vi.fn(async () =>
      answer({ detail: { diagnostics: [{ message: "upload a .urdf", next_action: "Rename it" }] } }, 400),
    );
    await expect(
      diagnoseFile(new File(["x"], "a.urdf"), undefined, fetchImpl as unknown as typeof fetch),
    ).rejects.toThrow("upload a .urdf. Rename it");
  });

  it("filters what is shown, never the report", () => {
    expect(shownFindings(BROKEN, new Set(["kinematics"]), false).map((f) => f.code)).toEqual([
      "JOINT_AXIS_ZERO",
    ]);
    expect(shownFindings(BROKEN, new Set(), true)).toHaveLength(2);
    expect(shownFindings(BROKEN, new Set(), false)).toHaveLength(BROKEN.findings.length);
  });
});

describe("guidance", () => {
  // The entry diagnostic:MESH_MISSING of rdsa/rdsa/guidance, written by rdsa/test/test_guidance.py.
  it("asks for the diagnostic's entry and takes 404 as no guidance", async () => {
    const fetchImpl = vi.fn(async () => answer(guidance));
    const got = await fetchGuidance("MESH_MISSING", fetchImpl as unknown as typeof fetch);
    expect(got?.id).toBe("diagnostic:MESH_MISSING");
    expect(fetchImpl.mock.calls[0]).toEqual(["/api/guidance/diagnostic%3AMESH_MISSING"]);
    const none = vi.fn(async () => answer({ detail: { code: "GUIDANCE_NOT_FOUND" } }, 404));
    expect(await fetchGuidance("NEW_CODE", none as unknown as typeof fetch)).toBeNull();
  });
});

describe("DoctorView", () => {
  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => "blob:report");
  });
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("diagnoses a dropped package and shows both faults with their ids", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(BROKEN)));
    render(<DoctorView />);
    fireEvent.change(screen.getByLabelText("Robot description"), {
      target: { files: [new File(["zip"], "doctor_broken_arm.zip")] },
    });
    const report = await screen.findByRole("region", { name: "Doctor report" });
    expect(within(report).getAllByText("FAIL").length).toBeGreaterThan(0);
    const findings = within(report).getAllByTestId("finding");
    expect(findings).toHaveLength(BROKEN.findings.length);
    expect(findings[0]).toHaveTextContent("MESH_MISSING");
    expect(findings[0]).toHaveTextContent(BROKEN.primary[0]);
    expect(findings[0]).toHaveTextContent("plan_repair set_mesh");
    expect(findings[1]).toHaveTextContent("JOINT_AXIS_ZERO");
    expect(screen.getByText("Probable primary faults")).toBeInTheDocument();

    fireEvent.click(within(report).getByRole("button", { name: /Kinematics/ }));
    expect(within(report).getAllByTestId("finding")).toHaveLength(1);
    expect(within(report).getByRole("status")).toHaveTextContent("hidden by the filter");
    expect(within(report).getAllByText("FAIL").length).toBeGreaterThan(0);
    fireEvent.click(within(report).getByRole("button", { name: /Kinematics/ }));
    fireEvent.click(within(report).getByLabelText("Errors only"));
    expect(within(report).getAllByTestId("finding")).toHaveLength(2);
    expect(within(report).getByRole("link", { name: /Report JSON/ })).toHaveAttribute(
      "href",
      "blob:report",
    );
  });

  it("shows the reviewed guidance of a finding, and says when there is none", async () => {
    const fetchMock = vi.fn(async (url: string) =>
      url.startsWith("/api/doctor")
        ? answer(BROKEN)
        : url.endsWith("MESH_MISSING")
          ? answer(guidance)
          : answer({ detail: { code: "GUIDANCE_NOT_FOUND" } }, 404),
    );
    vi.stubGlobal("fetch", fetchMock);
    render(<DoctorView />);
    fireEvent.change(screen.getByLabelText("Robot description"), {
      target: { files: [new File(["zip"], "doctor_broken_arm.zip")] },
    });
    const report = await screen.findByRole("region", { name: "Doctor report" });
    const [mesh, axis] = within(report).getAllByTestId("finding");
    fireEvent.click(within(mesh).getByRole("button", { name: /What this means/ }));
    const shown = await within(mesh).findByTestId("guidance");
    expect(shown).toHaveTextContent("A mesh file does not exist");
    expect(shown).toHaveTextContent("rdsa-doctor <path>");
    expect(within(mesh).getByRole("button", { name: /Hide guidance/ })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    fireEvent.click(within(axis).getByRole("button", { name: /What this means/ }));
    expect(await within(axis).findByText(/No reviewed guidance for/)).toBeInTheDocument();
  });

  it("asks which description when there are several", async () => {
    const choose = { ...BROKEN, needs_choice: true, entry_points: ["p/urdf/a.urdf", "p/urdf/b.urdf"] };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(answer(choose))
      .mockResolvedValueOnce(answer(BROKEN));
    vi.stubGlobal("fetch", fetchMock);
    render(<DoctorView />);
    fireEvent.change(screen.getByLabelText("Robot description"), {
      target: { files: [new File(["zip"], "p.zip")] },
    });
    const group = await screen.findByRole("group", { name: "Choose a description" });
    fireEvent.click(within(group).getByRole("button", { name: "p/urdf/b.urdf" }));
    await screen.findByRole("region", { name: "Doctor report" });
    expect(String(fetchMock.mock.calls[1][0])).toContain("entry=p%2Furdf%2Fb.urdf");
  });

  it("shows the error of a refused upload", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer({ detail: "too big" }, 413)));
    render(<DoctorView />);
    fireEvent.change(screen.getByLabelText("Robot description"), {
      target: { files: [new File(["zip"], "p.zip")] },
    });
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("too big"));
  });
});

describe("readiness on the Doctor page", () => {
  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => "blob:report");
  });
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("asks the server what the report supports per target, in words", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url !== "/api/readiness") return answer(BROKEN);
      const body = JSON.parse(String(init?.body)) as {
        target: keyof typeof MATRICES;
      };
      expect(body).toEqual({
        target: body.target,
        reports: [{ label: "doctor-report.json", report: BROKEN }],
      });
      return answer(MATRICES[body.target]);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<DoctorView />);
    fireEvent.change(screen.getByLabelText("Robot description"), {
      target: { files: [new File(["zip"], "doctor_broken_arm.zip")] },
    });
    const section = await screen.findByRole("region", { name: "Readiness" });
    const geometry = await within(section).findByRole("row", {
      name: /^Geometry/,
    });
    expect(geometry).toHaveTextContent("FAIL");
    expect(
      within(section).getByRole("row", { name: /^Passive dynamics/ }),
    ).toHaveTextContent("N/A");
    expect(
      within(section).getByRole("row", { name: /^Runtime execution/ }),
    ).toHaveTextContent("NOT_RUN");
    expect(section).toHaveTextContent("Nothing here approves hardware");

    fireEvent.change(within(section).getByLabelText("Target"), {
      target: { value: "mjcf" },
    });
    await waitFor(() =>
      expect(
        within(section).getByRole("row", { name: /^Passive dynamics/ }),
      ).toHaveTextContent("NOT_RUN"),
    );
    expect(
      within(section).getByRole("row", { name: /^Planning inputs/ }),
    ).toHaveTextContent("N/A");
  });

  it("shows no claim when the server refuses", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/api/readiness" ? answer({}, 400) : answer(BROKEN),
      ),
    );
    render(<DoctorView />);
    fireEvent.change(screen.getByLabelText("Robot description"), {
      target: { files: [new File(["zip"], "doctor_broken_arm.zip")] },
    });
    const section = await screen.findByRole("region", { name: "Readiness" });
    expect(await within(section).findByRole("alert")).toHaveTextContent("400");
    expect(within(section).queryByRole("table")).toBeNull();
  });
});
