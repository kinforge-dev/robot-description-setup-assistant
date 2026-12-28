import type { URDFRobot } from "urdf-loader";

/** Joints the user can move: not fixed ones, nor mimic joints, which follow another joint. */
export function movableJoints(robot: URDFRobot): string[] {
  return Object.entries(robot.joints)
    .filter(([, j]) => j.jointType !== "fixed" && !("mimicJoint" in j))
    .map(([name]) => name);
}
