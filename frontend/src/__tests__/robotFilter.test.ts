import { brand } from "./fixtures";
import { describe, expect, it } from "vitest";
import type { CategoryInfo } from "../api";
import { brandsFor, buildRobotFilter, EMPTY_FORM, formFor, type FilterForm } from "../robotFilter";

describe("buildRobotFilter", () => {
  it("omits empty fields", () => {
    expect(buildRobotFilter(EMPTY_FORM)).toEqual({});
  });

  it("maps populated fields to a RobotFilter", () => {
    const form: FilterForm = {
      searchText: "ur",
      category: "universal_robots",
      minPayload: "5",
      maxPayload: "",
      minReach: "",
      maxReach: "",
      dof: "6",
      collaborativeOnly: true,
      verifiedOn: "ros2-jazzy",
      sort: "payload",
    };
    expect(buildRobotFilter(form)).toEqual({
      search_text: "ur",
      category: "universal_robots",
      min_payload: 5,
      degrees_of_freedom: 6,
      collaborative_only: true,
      verified_on: "ros2-jazzy",
      sort_by: "payload",
    });
  });

  it("ignores non-numeric numeric fields", () => {
    const form: FilterForm = { ...EMPTY_FORM, minPayload: "abc" };
    expect(buildRobotFilter(form)).toEqual({});
  });
});

describe("formFor", () => {
  const brands: CategoryInfo[] = [
    brand({ id: "kuka", display_name: "KUKA", types: ["arm"] }),
    brand({ id: "robotiq", display_name: "Robotiq", types: ["end_effector"] }),
    brand({ id: "both", display_name: "Both", types: ["arm", "base"] }),
  ];
  const full: FilterForm = {
    searchText: "x",
    category: "kuka",
    minPayload: "1",
    maxPayload: "9",
    minReach: "100",
    maxReach: "900",
    dof: "6",
    collaborativeOnly: true,
    verifiedOn: "",
    sort: "reach",
  };

  it("keeps every filter for arms and for all kinds", () => {
    expect(formFor(full, "arm", brands)).toEqual(full);
    expect(formFor(full, "", brands)).toEqual(full);
  });

  it("leaves out what the other kinds do not have", () => {
    expect(formFor(full, "end_effector", brands)).toEqual({
      ...EMPTY_FORM,
      searchText: "x",
      minPayload: "1",
      maxPayload: "9",
    });
    expect(formFor(full, "base", brands)).toEqual({ ...EMPTY_FORM, searchText: "x" });
  });

  it("keeps the verified-on filter for every kind (#324)", () => {
    const tested = { ...full, verifiedOn: "mujoco" };
    expect(formFor(tested, "end_effector", brands).verifiedOn).toBe("mujoco");
    expect(formFor(tested, "base", brands).verifiedOn).toBe("mujoco");
  });

  it("keeps a sort by payload for grippers, but not one by reach (#222)", () => {
    expect(formFor({ ...full, sort: "payload" }, "end_effector", brands).sort).toBe("payload");
  });

  it("keeps a brand that has the kind", () => {
    const both = { ...full, category: "both" };
    expect(formFor(both, "base", brands).category).toBe("both");
    expect(formFor(both, "end_effector", brands).category).toBe("");
  });

  it("offers the brands of the kind", () => {
    const ids = (type: "" | "arm" | "end_effector" | "base") =>
      brandsFor(type, brands).map((b) => b.id);
    expect(ids("")).toEqual(["kuka", "robotiq", "both"]);
    expect(ids("arm")).toEqual(["kuka", "both"]);
    expect(ids("end_effector")).toEqual(["robotiq"]);
    expect(ids("base")).toEqual(["both"]);
  });
});
