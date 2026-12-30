import { brand } from "./fixtures";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { CategoryInfo, PartType } from "../api";
import { FilterPanel } from "../FilterPanel";
import { EMPTY_FORM } from "../robotFilter";

const categories: CategoryInfo[] = [
  brand({ id: "abb", display_name: "ABB", types: ["arm"] }),
  brand({ id: "kuka", display_name: "KUKA", types: ["arm"] }),
  brand({ id: "robotiq", display_name: "Robotiq", types: ["end_effector"] }),
  brand({ id: "bases", display_name: "Bases", types: ["base"] }),
];

function show(form = EMPTY_FORM, type: PartType | "" = "arm") {
  const onChange = vi.fn();
  render(
    <FilterPanel categories={categories} type={type} form={form} onChange={onChange} />,
  );
  return onChange;
}

describe("FilterPanel", () => {
  it("emits the search text", () => {
    const onChange = show();
    fireEvent.change(screen.getByPlaceholderText("Search robots..."), {
      target: { value: "ur" },
    });
    expect(onChange).toHaveBeenCalledWith({ ...EMPTY_FORM, searchText: "ur" });
  });

  it("offers the brands of the arms, but not those of the other parts", () => {
    const onChange = show();
    expect(screen.queryByText("Bases")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "KUKA" }));
    expect(onChange).toHaveBeenCalledWith({ ...EMPTY_FORM, category: "kuka" });
  });

  it("filters by the number of axes", () => {
    const onChange = show();
    fireEvent.click(screen.getByRole("button", { name: "7" }));
    expect(onChange).toHaveBeenCalledWith({ ...EMPTY_FORM, dof: "7" });
  });

  it("clears all filters", () => {
    const onChange = show({ ...EMPTY_FORM, searchText: "ur", dof: "6" });
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(onChange).toHaveBeenCalledWith(EMPTY_FORM);
  });

  it("has nothing to clear without a filter", () => {
    show();
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeDisabled();
  });

  it("shows only the filters that the kind of part has", () => {
    const form = { ...EMPTY_FORM, category: "kuka", dof: "6", minPayload: "2" };
    show(form, "end_effector");
    expect(screen.queryByText("Axes")).not.toBeInTheDocument();
    expect(screen.queryByText("Reach (mm)")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Collaborative only")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "KUKA" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Minimum payload (kg)")).toHaveValue(2);
  });

  it("does not offer to clear what does not apply here", () => {
    show({ ...EMPTY_FORM, dof: "6" }, "base");
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeDisabled();
  });

  it("groups the brands by kind when all kinds are shown (#222)", () => {
    show(EMPTY_FORM, "");
    const groups = screen.getAllByRole("group", { name: /Arms|Grippers and tools|Bases/ });
    expect(groups.map((g) => g.getAttribute("aria-label"))).toEqual([
      "Arms",
      "Grippers and tools",
      "Bases",
    ]);
  });

  it("sorts by payload or reach, and keeps the sort when the filters are cleared (#222)", () => {
    const onChange = show({ ...EMPTY_FORM, dof: "6" });
    fireEvent.change(screen.getByLabelText("Sort by"), { target: { value: "reach" } });
    expect(onChange).toHaveBeenCalledWith({ ...EMPTY_FORM, dof: "6", sort: "reach" });
    onChange.mockClear();
    cleanup();
    const again = show({ ...EMPTY_FORM, dof: "6", sort: "payload" });
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(again).toHaveBeenCalledWith({ ...EMPTY_FORM, sort: "payload" });
  });

  it("has nothing to clear when only the order is chosen", () => {
    show({ ...EMPTY_FORM, sort: "payload" });
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeDisabled();
  });

  it("offers no sort by reach for a gripper", () => {
    show(EMPTY_FORM, "end_effector");
    const options = [...(screen.getByLabelText("Sort by") as HTMLSelectElement).options];
    expect(options.map((o) => o.text)).toEqual(["Brand and model", "Payload"]);
  });

  it("links to the form that asks for a robot (#222)", () => {
    show();
    const link = screen.getByRole("link", { name: /ask for a robot/i });
    expect(link.getAttribute("href")).toMatch(/issues\/new\?template=robot\.yml$/);
  });
});
