import URDFLoader from "urdf-loader";
import { afterEach, describe, expect, it, vi } from "vitest";
import { movableJoints } from "../movableJoints";
import { homePose, jointRange, randomPose, randomPoseNote } from "../pose";

const cube = '<visual><geometry><box size="1 1 1"/></geometry></visual>';

/** Two cubes on the world link, which no joint connects, and an arm with a mimic joint. */
function robotWithCubesAt(x: number) {
  const urdf = `<robot name="r">
    <link name="world"/><link name="a">${cube}</link><link name="b">${cube}</link>
    <joint name="to_a" type="fixed"><parent link="world"/><child link="a"/></joint>
    <joint name="to_b" type="fixed"><origin xyz="${x} 0 0"/><parent link="world"/><child link="b"/></joint>
    <link name="arm"/><link name="follower"/>
    <joint name="turn" type="revolute"><parent link="world"/><child link="arm"/>
      <limit lower="-0.5" upper="2" effort="1" velocity="1"/></joint>
    <joint name="follow" type="revolute"><parent link="arm"/><child link="follower"/>
      <limit lower="-9" upper="9" effort="1" velocity="1"/>
      <mimic joint="turn" multiplier="2" offset="0.1"/></joint>
  </robot>`;
  const robot = new URDFLoader().parse(urdf);
  const ranges = Object.fromEntries(
    movableJoints(robot).map((name) => [name, jointRange(robot, name)]),
  );
  return { robot, ranges };
}

afterEach(() => vi.restoreAllMocks());

describe("randomPose", () => {
  it("stops at once when the estimate finds no overlap", () => {
    const { robot, ranges } = robotWithCubesAt(5);
    const random = vi.spyOn(Math, "random").mockReturnValue(0.5);
    expect(randomPose(robot, ranges)).toEqual({ pose: { turn: 0.75 }, overlaps: 0 });
    expect(random).toHaveBeenCalledTimes(1);
  });

  it("gives up after a while, and says that the parts may overlap", () => {
    const { robot, ranges } = robotWithCubesAt(0.1);
    const random = vi.spyOn(Math, "random").mockReturnValue(0.5);
    const { pose, overlaps } = randomPose(robot, ranges);
    expect(overlaps).toBe(1);
    expect(pose).toEqual({ turn: 0.75 });
    expect(random).toHaveBeenCalledTimes(60);
    expect(randomPoseNote(overlaps)).toMatch(/may overlap/);
    expect(randomPoseNote(overlaps)).toMatch(/estimate/);
  });

  it("never calls a pose free of collisions", () => {
    // These cubes overlap by 0.1, which the smaller boxes of the estimate can miss.
    const { robot, ranges } = robotWithCubesAt(0.9);
    const note = randomPoseNote(randomPose(robot, ranges).overlaps);
    expect(note).toMatch(/estimate/i);
    expect(randomPoseNote(0)).toMatch(/not a collision check/i);
    expect(note).not.toMatch(/free|safe|no collision/i);
  });

  it("keeps the limits, and moves the joint that follows", () => {
    const { robot, ranges } = robotWithCubesAt(5);
    expect(Object.keys(homePose(ranges))).toEqual(["turn"]);
    for (const [random, turn] of [[0, -0.5], [0.999999, 2]]) {
      vi.spyOn(Math, "random").mockReturnValue(random);
      expect(randomPose(robot, ranges).pose.turn).toBeCloseTo(turn, 4);
      expect(robot.joints.turn.angle).toBeCloseTo(turn, 4);
      expect(robot.joints.follow.angle).toBeCloseTo(2 * turn + 0.1, 4);
    }
  });
});
