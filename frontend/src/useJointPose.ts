import { useEffect, useMemo, useRef, useState, type MutableRefObject } from "react";
import type { URDFRobot } from "urdf-loader";
import { liveStatus, type LiveSource, type LiveState } from "./liveJoints";
import { compareRobots } from "./liveRobot";
import { movableJoints } from "./movableJoints";
import {
  applyPose,
  homePose,
  jointRange,
  type JointRange,
  type Pose,
  type SavedPose,
} from "./pose";
import type { Stage } from "./stage";

export interface JointPoseOptions {
  robotRef: MutableRefObject<URDFRobot | null>;
  stageRef: MutableRefObject<Stage | null>;
  urdfXml: string;
  poseKey?: string; // the pose stays while this does, as when a gripper is added to an arm
  savedPose?: MutableRefObject<SavedPose | null>; // to keep it when the view closes
  live?: LiveState | null;
  source: LiveSource;
}

/** The joints of the robot: their ranges, the pose the user set, and the live one. */
export function useJointPose({
  robotRef,
  stageRef,
  urdfXml,
  poseKey,
  savedPose,
  live,
  source,
}: JointPoseOptions) {
  // Kept when a part is added, which loads the scene again.
  const ownPose = useRef<SavedPose | null>(null);
  const poseRef = savedPose ?? ownPose;
  const [ranges, setRanges] = useState<Record<string, JointRange>>({});
  const [pose, setPose] = useState<Pose>({});
  const [poseNote, setPoseNote] = useState(""); // about a random pose, until it changes

  // The estimate was for the last model. It stays when only the collision shapes are added.
  useEffect(() => setPoseNote(""), [urdfXml]);

  /** A new robot: home, or the pose it had while the key is the same. */
  const startRobot = (robot: URDFRobot) => {
    const found = Object.fromEntries(
      movableJoints(robot).map((name) => [name, jointRange(robot, name)]),
    );
    const start = homePose(found);
    if (poseRef.current && poseRef.current.key === poseKey) {
      for (const [name, value] of Object.entries(poseRef.current.pose)) {
        if (name in found) start[name] = value;
      }
    }
    applyPose(robot, start);
    setRanges(found);
    setPose(start);
  };

  const show = (next: Pose) => {
    if (!robotRef.current) return;
    applyPose(robotRef.current, next);
    poseRef.current = { key: poseKey, pose: next };
    setPose(next);
    setPoseNote("");
    stageRef.current?.redraw();
  };

  // For the joints of the model in view, so nothing remains of the last one.
  const description = live?.description;
  const match = useMemo(
    () =>
      description
        ? compareRobots(urdfXml, description, source.prefix, Object.keys(ranges), source.topic)
        : null,
    [description, urdfXml, source, ranges],
  );
  // Only for this pair of robots. Not the match itself: it is new whenever the scene is.
  const pair = description
    ? JSON.stringify([urdfXml, description, source.prefix, source.topic])
    : null;
  const [anyway, setAnyway] = useState<string | null>(null);
  const status = useMemo(
    () =>
      live
        ? liveStatus(live, Object.keys(ranges), source, match, pair !== null && pair === anyway)
        : null,
    [live, ranges, source, match, pair, anyway],
  );

  useEffect(() => {
    const robot = robotRef.current;
    if (!robot || !status || Object.keys(status.pose).length === 0) return;
    applyPose(robot, status.pose);
    setPose((old) => ({ ...old, ...status.pose }));
    setPoseNote("");
    stageRef.current?.redraw();
  }, [robotRef, stageRef, status]);

  return {
    ranges,
    pose,
    poseNote,
    setPoseNote,
    status,
    startRobot,
    show,
    moveAnyway: () => setAnyway(pair),
  };
}
