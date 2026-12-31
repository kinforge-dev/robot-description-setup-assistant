import { DISCLAIMER, PROFILES } from "./compat";
import { Search, SlidersHorizontal } from "lucide-react";
import { useState } from "react";
import type { CategoryInfo, PartType } from "./api";
import {
  BRAND_GROUPS,
  brandsFor,
  EMPTY_FORM,
  formFor,
  hasField,
  isFiltered,
  sortsFor,
  type FilterForm,
} from "./robotFilter";
import { REPOSITORY } from "./site";
import { TaskPanel } from "./TaskPanel";
import type { TaskForm } from "./taskForm";

interface FilterPanelProps {
  categories: CategoryInfo[];
  brandsFailed?: boolean; // so there are none to choose from
  type: PartType | ""; // the tab above the list
  form: FilterForm;
  onChange: (form: FilterForm) => void;
  // A pick-and-place task to screen the arms with (#326); only where arms are listed.
  task?: TaskForm;
  onTaskChange?: (task: TaskForm) => void;
  profiles?: string[]; // that some part has a result for (#324)
}

interface ChoiceProps {
  label: string;
  value: string;
  options: { value: string; label: string }[];
  onChange: (value: string) => void;
}

interface Group {
  label: string;
  options: { value: string; label: string }[];
}

function Choice({
  label,
  value,
  options,
  onChange,
  groups,
}: ChoiceProps & { groups?: Group[] }) {
  const buttons = (list: { value: string; label: string }[]) =>
    list.map((option) => (
      <button
        key={option.value}
        type="button"
        aria-pressed={option.value === value}
        onClick={() => onChange(option.value)}
      >
        {option.label}
      </button>
    ));
  return (
    <fieldset className="choice">
      <legend>{label}</legend>
      <div>{buttons(options)}</div>
      {groups?.map((group) => (
        <div
          key={group.label}
          role="group"
          aria-label={group.label}
          className="choice-group"
        >
          <span>{group.label}</span>
          {buttons(group.options)}
        </div>
      ))}
    </fieldset>
  );
}

const AXES = ["", "4", "5", "6", "7"].map((n) => ({
  value: n,
  label: n || "Any",
}));

export function FilterPanel({
  categories,
  brandsFailed,
  type,
  form,
  onChange,
  task,
  onTaskChange,
  profiles = [],
}: FilterPanelProps) {
  // Only matters on narrow screens, where the filters are folded away.
  const [open, setOpen] = useState(false);

  const update = (patch: Partial<FilterForm>) =>
    onChange({ ...form, ...patch });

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

  const filtered = isFiltered(formFor(form, type, categories));
  const brandOptions = (types: PartType | "") =>
    brandsFor(types, categories).map((c) => ({
      value: c.id,
      label: c.display_name,
    }));
  // With all kinds, the brands of grippers and bases are not among those of the arms (#222).
  const groups = type
    ? undefined
    : BRAND_GROUPS.map(({ type: kind, label }) => ({
        label,
        options: brandOptions(kind),
      })).filter((group) => group.options.length > 0);

  return (
    <aside
      className={`filter-panel${open ? " open" : ""}`}
      aria-label="Filters"
    >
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
            <p className="pose-note">
              Not available, because the brands could not be loaded.
            </p>
          </fieldset>
        ) : (
          <Choice
            label="Brand"
            value={formFor(form, type, categories).category}
            options={[
              { value: "", label: "All" },
              ...(groups ? [] : brandOptions(type)),
            ]}
            groups={groups}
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
        {hasField(type, "minPayload") &&
          range("Payload (kg)", "minPayload", "maxPayload")}
        {hasField(type, "minReach") &&
          range("Reach (mm)", "minReach", "maxReach")}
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
        {profiles.length > 0 && (
          <label className="sort">
            <span>Verified on</span>
            <select
              value={form.verifiedOn}
              onChange={(e) => update({ verifiedOn: e.target.value })}
              aria-describedby="verified-note"
            >
              <option value="">Any, tested or not</option>
              {PROFILES.filter((p) => profiles.includes(p.id)).map((p) => (
                <option key={p.id} value={p.id}>
                  Passed on {p.label}
                </option>
              ))}
            </select>
            <span id="verified-note" className="pose-note">
              {DISCLAIMER}
            </span>
          </label>
        )}
        {sortsFor(type).length > 1 && (
          <label className="sort">
            <span>Sort by</span>
            <select
              value={formFor(form, type, categories).sort}
              onChange={(e) =>
                update({ sort: e.target.value as FilterForm["sort"] })
              }
            >
              {sortsFor(type).map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
        )}
        <button
          type="button"
          className="button"
          disabled={!filtered}
          onClick={() => update({ ...EMPTY_FORM, sort: form.sort })}
        >
          Clear filters
        </button>
        {task && onTaskChange && (type === "" || type === "arm") && (
          <TaskPanel form={task} onChange={onTaskChange} />
        )}
        <a
          className="request-robot"
          href={`${REPOSITORY}/issues/new?template=robot.yml`}
          target="_blank"
          rel="noreferrer"
        >
          Missing one? Ask for a robot
        </a>
      </div>
    </aside>
  );
}
