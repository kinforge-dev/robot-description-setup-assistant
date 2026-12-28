import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { CategoryInfo } from "../api";
import { FilterPanel } from "../FilterPanel";
import { EMPTY_FORM } from "../robotFilter";

const categories: CategoryInfo[] = [
  { id: "abb", display_name: "ABB", types: ["arm"] },
  { id: "kuka", display_name: "KUKA", types: ["arm"] },
  { id: "bases", display_name: "Bases", types: ["base"] },
];

function show(form = EMPTY_FORM) {
  const onChange = vi.fn();
  render(<FilterPanel categories={categories} form={form} onChange={onChange} />);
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

  it("offers the brands of the arms, but not the kinds of parts", () => {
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
});
