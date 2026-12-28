import type { CategoryInfo, PartType, RobotFilter } from "./api";

export interface FilterForm {
  searchText: string;
  category: string;
  minPayload: string;
  maxPayload: string;
  minReach: string;
  maxReach: string;
  dof: string;
  collaborativeOnly: boolean;
}

export const EMPTY_FORM: FilterForm = {
  searchText: "",
  category: "",
  minPayload: "",
  maxPayload: "",
  minReach: "",
  maxReach: "",
  dof: "",
  collaborativeOnly: false,
};

type Kind = PartType | ""; // "" is all kinds

/** What to filter by. Only arms have axes and a reach, and a base has no payload either. */
const FIELDS: Record<Kind, readonly (keyof FilterForm)[]> = {
  "": Object.keys(EMPTY_FORM) as (keyof FilterForm)[],
  arm: Object.keys(EMPTY_FORM) as (keyof FilterForm)[],
  end_effector: ["searchText", "category", "minPayload", "maxPayload"],
  base: ["searchText", "category"],
};

export const hasField = (type: Kind, field: keyof FilterForm) =>
  FIELDS[type].includes(field);

export const brandsFor = (type: Kind, brands: CategoryInfo[]) =>
  brands.filter((brand) => !type || brand.types.includes(type));

/** The part of the form that applies to this kind of part. The rest waits for its kind. */
export function formFor(
  form: FilterForm,
  type: Kind,
  brands: CategoryInfo[],
): FilterForm {
  const fits = brandsFor(type, brands).some((brand) => brand.id === form.category);
  return {
    ...EMPTY_FORM,
    ...Object.fromEntries(FIELDS[type].map((field) => [field, form[field]])),
    category: fits ? form.category : "",
  };
}

function num(value: string): number | undefined {
  if (value.trim() === "") return undefined;
  const n = Number(value);
  return Number.isFinite(n) ? n : undefined;
}

export function buildRobotFilter(form: FilterForm): RobotFilter {
  const f: RobotFilter = {};
  if (form.searchText.trim()) f.search_text = form.searchText.trim();
  if (form.category) f.category = form.category;
  const minP = num(form.minPayload);
  if (minP !== undefined) f.min_payload = minP;
  const maxP = num(form.maxPayload);
  if (maxP !== undefined) f.max_payload = maxP;
  const minR = num(form.minReach);
  if (minR !== undefined) f.min_reach = minR;
  const maxR = num(form.maxReach);
  if (maxR !== undefined) f.max_reach = maxR;
  const dof = num(form.dof);
  if (dof !== undefined) f.degrees_of_freedom = dof;
  if (form.collaborativeOnly) f.collaborative_only = true;
  return f;
}
