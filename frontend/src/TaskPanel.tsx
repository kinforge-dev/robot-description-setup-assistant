import { ClipboardCopy, ListChecks } from "lucide-react";
import { useState } from "react";
import type { PickPlaceTask } from "./pickPlace";
import { EMPTY_TASK, formOfFile, taskOf, type TaskForm } from "./taskForm";

interface TaskPanelProps {
  form: TaskForm;
  onChange: (form: TaskForm) => void;
}

/** The masses of a pick-and-place task, and a task file with its frames and poses (#326). */
export function TaskPanel({ form, onChange }: TaskPanelProps) {
  const [open, setOpen] = useState(taskOf(form) !== null);
  const [note, setNote] = useState("");
  const update = (patch: Partial<TaskForm>) => onChange({ ...form, ...patch });
  const task = taskOf(form);

  const load = async (file: File) => {
    try {
      const data = JSON.parse(await file.text()) as PickPlaceTask;
      if (data.schema !== "rdsa.pick-place-task") throw new Error("not an rdsa.pick-place-task");
      onChange(formOfFile(data, file.name));
      setNote("");
    } catch (error) {
      setNote(`${file.name} was not read: ${error instanceof Error ? error.message : error}`);
    }
  };

  return (
    <fieldset className="task-panel">
      <button
        type="button"
        className="task-toggle"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <ListChecks aria-hidden /> Pick-and-place task
      </button>
      {open && (
        <div className="task-fields">
          <p className="pose-note">
            Screens the arms against what they carry. Leave a field empty if it is not known:
            empty is unknown, never zero.
          </p>
          <label>
            <span>Workpiece mass (kg)</span>
            <input
              type="number"
              min={0}
              value={form.workpieceKg}
              onChange={(e) => update({ workpieceKg: e.target.value })}
            />
          </label>
          <label>
            <span>Tool mass (kg)</span>
            <input
              type="number"
              min={0}
              value={form.toolKg}
              onChange={(e) => update({ toolKg: e.target.value })}
            />
          </label>
          <label>
            <span>Adapter</span>
            <select
              value={form.adapter}
              onChange={(e) => update({ adapter: e.target.value as TaskForm["adapter"] })}
            >
              <option value="none">None</option>
              <option value="unknown">Mass not known</option>
              <option value="mass">Mass known</option>
            </select>
          </label>
          {form.adapter === "mass" && (
            <label>
              <span>Adapter mass (kg)</span>
              <input
                type="number"
                min={0}
                value={form.adapterKg}
                onChange={(e) => update({ adapterKg: e.target.value })}
              />
            </label>
          )}
          <label className="task-file">
            <span>Task file with frames and poses</span>
            <input
              type="file"
              accept=".json,application/json"
              aria-label="Task file"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) void load(file);
                e.target.value = "";
              }}
            />
            {form.fileName && (
              <span className="pose-note">
                {form.fileName}: {form.file?.waypoints?.length ?? 0} waypoints,{" "}
                {form.file?.bases?.length ?? 0} base poses
              </span>
            )}
          </label>
          {note && (
            <p className="notice" role="alert">
              {note}
            </p>
          )}
          <div className="task-actions">
            <button
              type="button"
              className="button"
              disabled={!task}
              title="The same rdsa.pick-place-task an agent gives screen_pick_place"
              onClick={() => {
                void navigator.clipboard
                  ?.writeText(JSON.stringify(task, null, 2))
                  .then(() => setNote(""));
              }}
            >
              <ClipboardCopy aria-hidden /> Copy task JSON
            </button>
            <button
              type="button"
              className="button"
              disabled={!task}
              onClick={() => onChange(EMPTY_TASK)}
            >
              Clear task
            </button>
          </div>
        </div>
      )}
    </fieldset>
  );
}
