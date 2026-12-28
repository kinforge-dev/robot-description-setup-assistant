import { Search, SlidersHorizontal } from "lucide-react";
import { useState } from "react";
import type { CategoryInfo } from "./api";
import { buildRobotFilter, EMPTY_FORM, type FilterForm } from "./robotFilter";

interface FilterPanelProps {
  categories: CategoryInfo[];
  form: FilterForm;
  onChange: (form: FilterForm) => void;
}

interface ChoiceProps {
  label: string;
  value: string;
  options: { value: string; label: string }[];
  onChange: (value: string) => void;
}

function Choice({ label, value, options, onChange }: ChoiceProps) {
  return (
    <fieldset className="choice">
      <legend>{label}</legend>
      <div>
        {options.map((option) => (
          <button
            key={option.value}
            type="button"
            aria-pressed={option.value === value}
            onClick={() => onChange(option.value)}
          >
            {option.label}
          </button>
        ))}
      </div>
    </fieldset>
  );
}

const AXES = ["", "4", "5", "6", "7"].map((n) => ({ value: n, label: n || "Any" }));

export function FilterPanel({ categories, form, onChange }: FilterPanelProps) {
  // Only matters on narrow screens, where the filters are folded away.
  const [open, setOpen] = useState(false);

  const update = (patch: Partial<FilterForm>) => onChange({ ...form, ...patch });

  const range = (
    label: string,
    min: "minPayload" | "minReach",
    max: "maxPayload" | "maxReach",
  ) => (
    <fieldset className="range">
      <legend>{label}</legend>
      <div>
        {([min, max] as const).map((key) => (
          <input
            key={key}
            type="number"
            min={0}
            placeholder={key === min ? "Min" : "Max"}
            aria-label={`${key === min ? "Minimum" : "Maximum"} ${label.toLowerCase()}`}
            value={form[key]}
            onChange={(e) => update({ [key]: e.target.value })}
          />
        ))}
      </div>
    </fieldset>
  );

  const filtered = Object.keys(buildRobotFilter(form)).length > 0;

  return (
    <aside className={`filter-panel${open ? " open" : ""}`} aria-label="Filters">
      <div className="search-row">
        <label className="search">
          <Search aria-hidden />
          <input
            type="search"
            placeholder="Search robots..."
            aria-label="Search robots"
            value={form.searchText}
            onChange={(e) => update({ searchText: e.target.value })}
          />
        </label>
        <button
          type="button"
          className="button filter-toggle"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          <SlidersHorizontal aria-hidden /> Filters
        </button>
      </div>
      <div className="filter-fields">
        <Choice
          label="Brand"
          value={form.category}
          options={[
            { value: "", label: "All" },
            // The tabs above the list select the other kinds of parts.
            ...categories
              .filter((c) => c.types.includes("arm"))
              .map((c) => ({ value: c.id, label: c.display_name })),
          ]}
          onChange={(category) => update({ category })}
        />
        <Choice
          label="Axes"
          value={form.dof}
          options={AXES}
          onChange={(dof) => update({ dof })}
        />
        {range("Payload (kg)", "minPayload", "maxPayload")}
        {range("Reach (mm)", "minReach", "maxReach")}
        <label className="switch">
          <input
            type="checkbox"
            checked={form.collaborativeOnly}
            onChange={(e) => update({ collaborativeOnly: e.target.checked })}
          />
          Collaborative only
        </label>
        <button
          type="button"
          className="button"
          disabled={!filtered}
          onClick={() => update(EMPTY_FORM)}
        >
          Clear filters
        </button>
      </div>
    </aside>
  );
}
