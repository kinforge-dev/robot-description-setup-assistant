import { describe, expect, it } from "vitest";
import { catalogFrames } from "../parts";
import { part } from "./fixtures";

const arm = part({ id: "ur3", display_name: "UR3", category: "ur", flange: "tool0" });
const gripper = (tcp: string) =>
  part({ id: "g", display_name: "G", category: "r", type: "end_effector", flange: "", tcp });

describe("the frames of a catalog assembly", () => {
  it("show the flange of the arm and the tool point of the gripper (#215)", () => {
    expect(catalogFrames({ arm, end_effector: gripper("0 0 0.149") })).toEqual([
      { link: "tool0", kind: "flange" },
      { link: "g_tcp", kind: "mount" },
    ]);
  });

  it("show the tool point of a gripper alone, and none of a gripper that has none", () => {
    expect(catalogFrames({ end_effector: gripper("0 0 0.1") })).toEqual([
      { link: "g_tcp", kind: "mount" },
    ]);
    expect(catalogFrames({ arm, end_effector: gripper("") })).toEqual([
      { link: "tool0", kind: "flange" },
    ]);
  });
});
