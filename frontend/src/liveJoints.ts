import type { Match } from "./liveRobot";

/** Where the joints come from. Each viewer has its own. */
export interface LiveSource {
  topic: string;
  prefix: string; // that ROS puts before the joint names of the model
}

export const DEFAULT_SOURCE: LiveSource = { topic: "/joint_states", prefix: "" };

/** What the app last said about the joint states of a topic. */
export interface LiveState {
  joints: Record<string, number>;
  ages: Record<string, number>; // seconds since ROS delivered the joint
  topics?: string[]; // all with joint states
  /** The URDF that ROS publishes next to the joints. In a message only when it changes. */
  description?: string | null;
  error?: string; // why there are no joints. The next try follows by itself
  connecting?: boolean;
}

export const CONNECTING: LiveState = { joints: {}, ages: {}, connecting: true };

export const failed = (error: string): LiveState => ({ joints: {}, ages: {}, error });

/** Drivers publish at 10 Hz and more, joint_state_publisher too. */
export const STALE_AFTER_S = 2;

function isNumbers(value: unknown): value is Record<string, number> {
  return (
    typeof value === "object" &&
    value !== null &&
    Object.values(value).every((v) => typeof v === "number")
  );
}

export function parseJointMessage(data: string): LiveState {
  try {
    const { joints, ages, topics, description, error } = JSON.parse(data);
    if (error) return failed(String(error));
    if (isNumbers(joints) && isNumbers(ages)) {
      return {
        joints,
        ages,
        ...(Array.isArray(topics) && { topics }),
        ...(description !== undefined && { description }),
      };
    }
  } catch {
    // Not JSON, or not an object.
  }
  return failed("unreadable answer from the app");
}

export interface LiveStatus {
  /**
   * Only "live" means that ROS moves every joint, and that its robot is the one in view.
   * "unverified": the names fit, but nothing says whose joints they are.
   */
  kind: "live" | "unverified" | "partial" | "stale" | "waiting" | "mismatch" | "error";
  text: string;
  robot: string; // what is known about the robot behind the joints
  pose: Record<string, number>; // the joints of the model that ROS moves now
}

/** What the live joints mean for a model with these joints. */
export function liveStatus(
  state: LiveState,
  modelJoints: string[],
  { topic, prefix }: LiveSource = DEFAULT_SOURCE,
  match: Match | null = null, // null: ROS sends no description to compare with
  anyway = false, // the user wants to see another robot move this one
): LiveStatus {
  let robot = "";
  const say = (kind: LiveStatus["kind"], text: string, pose = {}) => ({
    kind,
    text,
    robot,
    pose,
  });
  if (state.error) return say("error", `Not live: ${state.error}. Trying again.`);
  if (state.connecting) return say("waiting", "Connecting to ROS…");
  if (modelJoints.length === 0) return say("waiting", "This model has no joints to move.");
  if (Object.keys(state.joints).length === 0) {
    return say("waiting", `Waiting for ${topic}. Nothing has come yet.`);
  }
  const position = (name: string) => state.joints[prefix + name];
  const age = (name: string) => state.ages[prefix + name] ?? Infinity;
  const known = modelJoints.filter((name) => position(name) !== undefined);
  if (known.length === 0) {
    const wanted = prefix ? `, such as ${prefix}${modelJoints[0]}` : "";
    const found = Object.keys(state.joints)[0];
    return say(
      "waiting",
      `${topic} has no joint of this model${wanted}. It has ${found}, for example.`,
    );
  }
  const fresh = known.filter((name) => age(name) <= STALE_AFTER_S);
  if (fresh.length === 0) {
    const last = Math.round(Math.min(...known.map(age)));
    return say("stale", `Not live: the last joint states came ${last} s ago.`);
  }
  robot = match
    ? match.text
    : "Robot not verified: ROS publishes no description of it. Other robots can have the same joint names.";
  if (match && !match.same && !anyway) {
    return say("mismatch", `Not live: ${topic} is of another robot.`);
  }
  const pose = Object.fromEntries(fresh.map((name) => [name, position(name)]));
  if (fresh.length < modelJoints.length) {
    const count = `${fresh.length} of ${modelJoints.length}`;
    return say("partial", `Live from ${topic}: only ${count} joints`, pose);
  }
  const text = `Live from ${topic}: all ${fresh.length} joints`;
  return say(match?.same ? "live" : "unverified", text, pose);
}
