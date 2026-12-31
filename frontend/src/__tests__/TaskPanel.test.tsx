import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import type { RobotConfig } from "../api";
import { screenTask } from "../pickPlace";
import { TaskPanel } from "../TaskPanel";
import { TaskResults } from "../TaskResults";
import { EMPTY_TASK, formOfFile, taskOf, type TaskForm } from "../taskForm";
import data from "./pickPlaceCases.json";

const arms = data.catalog.map(
  (p) =>
    ({
      id: p.id,
      display_name: p.id,
      category: p.brand,
      type: p.type,
      specifications: {
        degrees_of_freedom: p.specifications.axes,
        payload_kg: p.specifications.payload_kg,
        reach_mm: p.specifications.reach_mm,
        weight_kg: p.specifications.weight_kg,
        repeatability_mm: 0,
        collaborative: p.specifications.collaborative,
      },
    }) as RobotConfig,
);

/** The panel and the list it feeds, as the catalog page puts them together. */
function Page() {
  const [form, setForm] = useState<TaskForm>(EMPTY_TASK);
  const task = taskOf(form);
  return (
    <>
      <TaskPanel form={form} onChange={setForm} />
      {task && (
        <TaskResults
          screen={screenTask(task, arms)}
          robots={new Map(arms.map((a) => [a.id, a]))}
          onSelect={() => {}}
        />
      )}
    </>
  );
}

describe("the pick-and-place task in the filter panel", () => {
  it("screens 15 kg and a 6 kg tool with an adapter of unknown mass", () => {
    render(<Page />);
    fireEvent.click(screen.getByRole("button", { name: /pick-and-place task/i }));
    fireEvent.change(screen.getByLabelText("Workpiece mass (kg)"), { target: { value: "15" } });
    fireEvent.change(screen.getByLabelText("Tool mass (kg)"), { target: { value: "6" } });
    fireEvent.change(screen.getByLabelText("Adapter"), { target: { value: "unknown" } });
    expect(screen.getByText("21 kg")).toBeInTheDocument();
    expect(screen.getByText(/before mass of adapter/)).toBeInTheDocument();
    // The 20 kg arm is excluded; the larger ones stay open, none is a candidate.
    expect(screen.getByText("Excluded (1)")).toBeInTheDocument();
    expect(screen.getByText(/0 candidates/)).toBeInTheDocument();
    expect(screen.getByText(/What is the mass of the adapter adapter_plate\?/)).toBeInTheDocument();
  });

  it("tells unknown from none", () => {
    const none = taskOf({ ...EMPTY_TASK, workpieceKg: "15", toolKg: "6" })!;
    expect(none.adapters).toEqual([]);
    const unknown = taskOf({ ...EMPTY_TASK, workpieceKg: "15", adapter: "unknown" })!;
    expect(unknown.adapters).toEqual([{ id: "adapter_plate" }]);
    expect(unknown.tool?.mass_kg).toBeNull();
    expect(taskOf(EMPTY_TASK)).toBeNull();
  });

  it("keeps the frames and poses of a task file", () => {
    const file = data.cases[1].task as Parameters<typeof formOfFile>[0];
    const form = formOfFile(file, "conveyor-to-pallet.json");
    expect(form.adapter).toBe("mass");
    const task = taskOf({ ...form, workpieceKg: "22" })!;
    expect(task.waypoints).toEqual(file.waypoints);
    expect(task.workpiece?.grasp).toEqual(file.workpiece?.grasp);
    expect(screenTask(task, arms).gripper).toBe("fail"); // 22 kg on a 20 kg grip
  });
});
