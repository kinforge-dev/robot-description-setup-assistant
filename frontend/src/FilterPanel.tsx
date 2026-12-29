import { Search, SlidersHorizontal } from "lucide-react";
import { useState } from "react";
import type { CategoryInfo, PartType } from "./api";
import {
  brandsFor,
  buildRobotFilter,
  EMPTY_FORM,
  formFor,
  hasField,
  type FilterForm,
} from "./robotFilter";

interface FilterPanelProps {
  categories: CategoryInfo[];
  brandsFailed?: boolean; // so there are none to choose from
  type: PartType | ""; // the tab above the list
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

export function FilterPanel({
  categories,
  brandsFailed,
  type,
  form,
  onChange,
}: FilterPanelProps) {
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

  const filtered = Object.keys(buildRobotFilter(formFor(form, type, categories))).length > 0;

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
        {brandsFailed && categories.length === 0 ? (
          <fieldset className="choice">
            <legend>Brand</legend>
            <p className="pose-note">Not available, because the brands could not be loaded.</p>
          </fieldset>
        ) : (
          <Choice
            label="Brand"
            value={formFor(form, type, categories).category}
            options={[
              { value: "", label: "All" },
              ...brandsFor(type, categories).map((c) => ({
                value: c.id,
                label: c.display_name,
              })),
            ]}
            onChange={(category) => update({ category })}
          />
        )}
        {hasField(type, "dof") && (
          <Choice
            label="Axes"
            value={form.dof}
            options={AXES}
            onChange={(dof) => update({ dof })}
          />
        )}
        {hasField(type, "minPayload") && range("Payload (kg)", "minPayload", "maxPayload")}
        {hasField(type, "minReach") && range("Reach (mm)", "minReach", "maxReach")}
        {hasField(type, "collaborativeOnly") && (
          <label className="switch">
            <input
              type="checkbox"
              checked={form.collaborativeOnly}
              onChange={(e) => update({ collaborativeOnly: e.target.checked })}
            />
            Collaborative only
          </label>
        )}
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
