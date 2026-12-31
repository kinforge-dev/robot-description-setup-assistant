import type { PickPlaceTask } from "./pickPlace";

/**
 * The pick-and-place task of the filter panel (#326). Empty is unknown, never zero; an adapter
 * of unknown mass is not the same as no adapter. A task file (rdsa.pick-place-task, such as
 * schemas/examples/pick-place/*.json) brings the frames and poses; the fields set its masses.
 */
export interface TaskForm {
  workpieceKg: string;
  toolKg: string;
  adapter: "none" | "unknown" | "mass";
  adapterKg: string;
  file: PickPlaceTask | null;
  fileName: string;
}

export const EMPTY_TASK: TaskForm = {
  workpieceKg: "",
  toolKg: "",
  adapter: "none",
  adapterKg: "",
  file: null,
  fileName: "",
};

function kg(value: string): number | null {
  if (value.trim() === "") return null;
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 ? n : null;
}

/** The form as a task, or null while nothing is given. */
export function taskOf(form: TaskForm): PickPlaceTask | null {
  const workpiece = kg(form.workpieceKg);
  const tool = kg(form.toolKg);
  if (!form.file && workpiece === null && tool === null && form.adapter === "none") return null;
  const base: PickPlaceTask = form.file ?? {
    schema: "rdsa.pick-place-task",
    version: "1.0",
    units: { length: "mm", angle: "deg" },
  };
  const adapters =
    form.adapter === "none"
      ? (base.adapters ?? [])
      : [
          {
            id: base.adapters?.[0]?.id ?? "adapter_plate",
            ...(form.adapter === "mass" && kg(form.adapterKg) !== null
              ? { mass_kg: kg(form.adapterKg)! }
              : {}),
          },
          ...(base.adapters ?? []).slice(1),
        ];
  return {
    ...base,
    workpiece: { ...base.workpiece, mass_kg: workpiece ?? base.workpiece?.mass_kg ?? null },
    tool: { ...base.tool, mass_kg: tool ?? base.tool?.mass_kg ?? null },
    adapters,
  };
}

/** The fields of a task file, so that they show what it says. */
export function formOfFile(task: PickPlaceTask, fileName: string): TaskForm {
  const text = (v?: number | null) => (v === null || v === undefined ? "" : String(v));
  const adapter = task.adapters?.[0];
  return {
    workpieceKg: text(task.workpiece?.mass_kg),
    toolKg: text(task.tool?.mass_kg),
    adapter: !adapter ? "none" : adapter.mass_kg === null || adapter.mass_kg === undefined ? "unknown" : "mass",
    adapterKg: text(adapter?.mass_kg),
    file: task,
    fileName,
  };
}
