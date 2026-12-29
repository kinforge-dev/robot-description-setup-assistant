import { Home, Shuffle } from "lucide-react";
import type { LiveStatus } from "./liveJoints";
import { formatJointValue, type JointRange, type Pose } from "./pose";

interface JointControlsProps {
  ranges: Record<string, JointRange>;
  pose: Pose;
  live: LiveStatus | null; // null while the user moves the joints
  note?: string; // about the pose
  onChange: (name: string, value: number) => void;
  onHome: () => void;
  onRandomize: () => void;
  onAnyway?: () => void; // follow another robot
}

export function JointControls({
  ranges,
  pose,
  live,
  note,
  onChange,
  onHome,
  onRandomize,
  onAnyway,
}: JointControlsProps) {
  const joints = Object.entries(ranges);
  if (joints.length === 0 && !live) return null;
  // Joints that ROS does not move stay in the hands of the user.
  const driven = live?.pose ?? {};
  return (
    <section className="joints" aria-label="Joints">
      <header className="panel-head">
        <h3>Joints</h3>
        {live && (
          // Not read out while it counts the seconds.
          <p
            className={`live-note ${live.kind}`}
            aria-live={live.kind === "stale" ? "off" : "polite"}
          >
            {live.text}
          </p>
        )}
        {live?.robot && (
          <p className="pose-note" aria-live="polite">
            {live.robot}
          </p>
        )}
        {live?.kind === "mismatch" && (
          <div className="button-row">
            <button type="button" className="button small" onClick={onAnyway}>
              Move it anyway
            </button>
          </div>
        )}
        {joints.length > 0 && Object.keys(driven).length === 0 && (
          <div className="button-row">
            <button type="button" className="button small" onClick={onHome}>
              <Home aria-hidden /> Home
            </button>
            <button
              type="button"
              className="button small"
              title="A random pose for a look at the robot. Overlaps are only estimated."
              onClick={onRandomize}
            >
              <Shuffle aria-hidden /> Randomize pose
            </button>
          </div>
        )}
        {note && (
          <p className="pose-note" aria-live="polite">
            {note}
          </p>
        )}
      </header>
      {joints.map(([name, { min, max, linear }]) => (
        <label className="joint-row" key={name}>
          <span className="joint-name">{name}</span>
          <output>{formatJointValue(pose[name] ?? 0, linear)}</output>
          <input
            type="range"
            min={min}
            max={max}
            step={(max - min) / 500}
            value={pose[name] ?? 0}
            disabled={name in driven}
            onChange={(e) => onChange(name, Number(e.target.value))}
          />
        </label>
      ))}
    </section>
  );
}
