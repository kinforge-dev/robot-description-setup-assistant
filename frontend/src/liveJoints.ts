/** What the app last said about /joint_states. */
export interface LiveState {
  joints: Record<string, number>;
  ages: Record<string, number>; // seconds since ROS delivered the joint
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
    const { joints, ages, error } = JSON.parse(data);
    if (error) return failed(String(error));
    if (isNumbers(joints) && isNumbers(ages)) return { joints, ages };
  } catch {
    // Not JSON, or not an object.
  }
  return failed("unreadable answer from the app");
}

export interface LiveStatus {
  /** Only "live" means that ROS moves every joint of the model. */
  kind: "live" | "partial" | "stale" | "waiting" | "error";
  text: string;
  pose: Record<string, number>; // the joints of the model that ROS moves now
}

/** What the live joints mean for a model with these joints. */
export function liveStatus(state: LiveState, modelJoints: string[]): LiveStatus {
  const say = (kind: LiveStatus["kind"], text: string, pose = {}) => ({ kind, text, pose });
  if (state.error) return say("error", `Not live: ${state.error}. Trying again.`);
  if (state.connecting) return say("waiting", "Connecting to ROS…");
  if (modelJoints.length === 0) return say("waiting", "This model has no joints to move.");
  if (Object.keys(state.joints).length === 0) {
    return say("waiting", "Waiting for /joint_states. Nothing has come yet.");
  }
  const known = modelJoints.filter((name) => name in state.joints);
  if (known.length === 0) {
    return say("waiting", "/joint_states has no joint of this model.");
  }
  const age = (name: string) => state.ages[name] ?? Infinity;
  const fresh = known.filter((name) => age(name) <= STALE_AFTER_S);
  if (fresh.length === 0) {
    const last = Math.round(Math.min(...known.map(age)));
    return say("stale", `Not live: the last joint states came ${last} s ago.`);
  }
  const pose = Object.fromEntries(fresh.map((name) => [name, state.joints[name]]));
  return fresh.length < modelJoints.length
    ? say("partial", `Live from ROS: only ${fresh.length} of ${modelJoints.length} joints`, pose)
    : say("live", `Live from ROS: all ${fresh.length} joints`, pose);
}
