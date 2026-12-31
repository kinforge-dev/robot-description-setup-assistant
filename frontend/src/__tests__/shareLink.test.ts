import { describe, expect, it } from "vitest";
import { linkOf, readLink, type LinkState } from "../shareLink";
import { EMPTY_FORM } from "../robotFilter";

const catalog: LinkState = { view: "catalog", typeFilter: "", filter: EMPTY_FORM };

describe("the address of what the page shows (#214)", () => {
  it("names the page", () => {
    expect(linkOf({ view: "start" })).toBe("#/");
    expect(linkOf(catalog)).toBe("#/catalog");
    expect(linkOf({ view: "builder", assembly: {}, turns: {} })).toBe("#/build");
    expect(linkOf({ view: "doctor" })).toBe("#/doctor");
    expect(readLink("#/doctor")).toEqual({ view: "doctor" });
    expect(linkOf({ view: "track" })).toBe("#/track");
    expect(readLink("#/track")).toEqual({ view: "track" });
  });

  it("names a robot, the filters, and the parts with their turns", () => {
    const filters = {
      ...catalog,
      typeFilter: "arm" as const,
      filter: { ...EMPTY_FORM, searchText: "ur 5", minPayload: "3", collaborativeOnly: true, sort: "reach" as const },
    };
    expect(linkOf(filters)).toBe("#/catalog?type=arm&q=ur+5&min_payload=3&cobot=1&sort=reach");
    expect(linkOf({ ...filters, robot: "ur5e" })).toBe(
      "#/robot/ur5e?type=arm&q=ur+5&min_payload=3&cobot=1&sort=reach",
    );
    const build = { arm: "ur5e", end_effector: "robotiq_2f85" };
    expect(linkOf({ view: "builder", assembly: build, turns: { robotiq_2f85: 90 } })).toBe(
      "#/build?arm=ur5e&end_effector=robotiq_2f85&turn.robotiq_2f85=90",
    );
    const moved = { robotiq_2f85: [0, 0, 25, 90, 0] as const };
    expect(linkOf({ view: "builder", assembly: build, turns: {}, offsets: moved })).toBe(
      "#/build?arm=ur5e&end_effector=robotiq_2f85&at.robotiq_2f85=0%2C0%2C25%2C90%2C0",
    );
  });

  it("reads back what it wrote", () => {
    for (const state of [
      { view: "start" },
      catalog,
      { ...catalog, typeFilter: "base", filter: { ...EMPTY_FORM, category: "bases" } },
      { ...catalog, robot: "ur3", filter: { ...EMPTY_FORM, dof: "6", maxReach: "900" } },
      { view: "builder", assembly: { arm: "ur3", base: "floor_plate" }, turns: { ur3: -45 } },
      {
        view: "builder",
        assembly: { arm: "ur3", base: "floor_plate" },
        turns: {},
        offsets: { ur3: [100, 0, 0, 0, -90] },
      },
    ] as LinkState[]) {
      expect(readLink(linkOf(state))).toEqual(state);
    }
  });

  it("is no address of the page without a hash, and ignores what it does not know", () => {
    expect(readLink("")).toBeNull();
    expect(readLink("#top")).toBeNull();
    expect(readLink("#/build?arm=ur3&at.ur3=1,2&at.x=1,2,3,4,5")).toEqual({
      view: "builder",
      assembly: { arm: "ur3" },
      turns: {},
    });
    expect(readLink("#/build?arm=ur3&wing=x&turn.ur3=abc&turn.other=30")).toEqual({
      view: "builder",
      assembly: { arm: "ur3" },
      turns: {},
    });
    expect(readLink("#/catalog?type=leg&sort=price")).toEqual(catalog);
  });
});

describe("a link never names the user's own parts (#319)", () => {
  const own = "custom_acme_secret_gripper_k3j9";
  it("leaves them out of what it writes", () => {
    const link = linkOf({
      view: "builder",
      assembly: { arm: "ur5e", end_effector: own },
      turns: { [own]: 90, ur5e: 45 },
      offsets: { [own]: [0, 0, 25, 0, 0] },
    });
    expect(link).toBe("#/build?arm=ur5e&turn.ur5e=45");
    expect(linkOf({ ...catalog, robot: own })).toBe("#/catalog");
  });

  it("ignores them in what it reads", () => {
    expect(readLink(`#/build?arm=ur5e&end_effector=${own}&turn.${own}=90`)).toEqual({
      view: "builder",
      assembly: { arm: "ur5e" },
      turns: {},
    });
    expect(readLink(`#/robot/${own}`)).toEqual({ ...catalog });
  });
});
