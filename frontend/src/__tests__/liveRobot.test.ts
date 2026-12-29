import { describe, expect, it } from "vitest";
import { compareRobots } from "../liveRobot";

const arm = (length: number, prefix = "", rpy = "0 0 0", more = "") =>
  `<robot name="r"><link name="world"/>
    <joint name="${prefix}joint_1" type="revolute"><origin xyz="0 0 ${length}" rpy="${rpy}"/>
      <axis xyz="0 0 1"/></joint>
    <joint name="${prefix}joint_2" type="revolute"><axis xyz="0 1 0"/></joint>
    <joint name="${prefix}end" type="fixed"/>${more}
  </robot>`;
const compare = (model: string, described: string, prefix = "") =>
  compareRobots(model, described, prefix, ["joint_1", "joint_2"], "/cell_a/joint_states");

describe("compareRobots", () => {
  it("knows the same robot, also with a prefix, more joints and other numbers", () => {
    expect(compare(arm(0.4), arm(0.4))).toMatchObject({ same: true });
    const gripper = '<joint name="cell_a_finger" type="prismatic"/>';
    const theirs = arm(0.4001, "cell_a_", "6.28319 0 0", gripper);
    const match = compare(arm(0.4), theirs, "cell_a_");
    expect(match.same).toBe(true);
    expect(match.text).toContain("/cell_a/robot_description");
  });

  it.each([
    ["a longer one", arm(0.45)],
    ["one that is turned", arm(0.4, "", "0 0 1.57")],
    ["one with other axes", arm(0.4).replace("0 1 0", "1 0 0")],
    ["one with other names", arm(0.4, "cell_a_")],
    ["one that slides", arm(0.4).replace("revolute", "prismatic")],
    ["one without numbers", arm(NaN)],
    ["something that is no XML", "not a robot"],
  ])("knows %s from it", (_, theirs) => {
    const match = compare(arm(0.4), theirs);
    expect(match.same).toBe(false);
    expect(match.text).toMatch(/another robot: \d of 2 joints differ/);
  });
});
