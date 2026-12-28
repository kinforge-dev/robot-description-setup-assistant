import { describe, expect, it } from "vitest";
import URDFLoader from "urdf-loader";
import { movableJoints } from "../movableJoints";

const joint = (name: string, type: string, parent: string, child: string, extra = "") =>
  `<joint name="${name}" type="${type}"><parent link="${parent}"/><child link="${child}"/>
   <axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/>${extra}</joint>`;

const urdf = `<robot name="r">
  <link name="a"/><link name="b"/><link name="c"/><link name="d"/>
  ${joint("joint_1", "revolute", "a", "b")}
  ${joint("joint_1_parallel", "revolute", "b", "c", '<mimic joint="joint_1" multiplier="-1"/>')}
  ${joint("tool", "fixed", "c", "d")}
</robot>`;

describe("movableJoints", () => {
  it("leaves out fixed and mimic joints, and mimic joints follow", () => {
    const robot = new URDFLoader().parse(urdf);
    expect(movableJoints(robot)).toEqual(["joint_1"]);
    robot.setJointValue("joint_1", 0.5);
    expect(robot.joints["joint_1_parallel"].angle).toBeCloseTo(-0.5);
  });
});
