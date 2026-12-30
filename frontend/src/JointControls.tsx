import { Copy, Home, Shuffle } from "lucide-react";
import { useState } from "react";
import type { LiveStatus } from "./liveJoints";
import { poseYaml } from "./packagePose";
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
  const [copied, setCopied] = useState("");
  const joints = Object.entries(ranges);
  if (joints.length === 0 && !live) return null;
  const copy = () => {
    // Only the joints of this robot, in the order of its sliders.
    const shown = Object.fromEntries(joints.map(([name]) => [name, pose[name] ?? 0]));
    navigator.clipboard.writeText(poseYaml(shown)).then(
      () => setCopied("Copied as YAML for joint_state_publisher."),
      () => setCopied("The browser did not allow copying."),
    );
  };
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
        {joints.length > 0 && (
          <div className="button-row">
            <button
              type="button"
              className="button small"
              title="The positions in rad and m, as YAML: the downloaded package starts in this pose too"
              onClick={copy}
            >
              <Copy aria-hidden /> Copy pose
            </button>
            {copied && (
              <span className="pose-note" role="status">
                {copied}
              </span>
            )}
          </div>
        )}
        {note && (
          <p className="pose-note" aria-live="polite">
            {note}
          </p>
        )}
      </header>
      {joints.map(([name, { min, max, linear }]) => {
        // Degrees or mm for people, rad or m for the model.
        const scale = linear ? 1000 : 180 / Math.PI;
        const unit = linear ? "mm" : "degrees";
        return (
          <div className="joint-row" key={name}>
            <label className="joint-name" htmlFor={`joint-${name}`}>
              {name}
            </label>
            <input
              className="joint-value"
              type="number"
              aria-label={`${name} in ${unit}`}
              title={`Type a value in ${unit}`}
              step={1}
              min={Math.round(min * scale * 10) / 10}
              max={Math.round(max * scale * 10) / 10}
              value={Math.round((pose[name] ?? 0) * scale * 10) / 10}
              disabled={name in driven}
              onChange={(e) => {
                if (e.target.value === "" || !Number.isFinite(e.target.valueAsNumber)) return;
                onChange(name, Math.min(max, Math.max(min, e.target.valueAsNumber / scale)));
              }}
            />
            <input
              id={`joint-${name}`}
              type="range"
              min={min}
              max={max}
              step={(max - min) / 500}
              value={pose[name] ?? 0}
              disabled={name in driven}
              onChange={(e) => onChange(name, Number(e.target.value))}
            />
            <span className="joint-limits" aria-hidden>
              {formatJointValue(min, linear)} … {formatJointValue(max, linear)}
            </span>
          </div>
        );
      })}
    </section>
  );
}
