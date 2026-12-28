import { Home, Shuffle } from "lucide-react";
import { formatJointValue, type JointRange, type Pose } from "./pose";

interface JointControlsProps {
  ranges: Record<string, JointRange>;
  pose: Pose;
  live: boolean;
  onChange: (name: string, value: number) => void;
  onHome: () => void;
  onRandomize: () => void;
}

export function JointControls({
  ranges,
  pose,
  live,
  onChange,
  onHome,
  onRandomize,
}: JointControlsProps) {
  const joints = Object.entries(ranges);
  if (joints.length === 0) return null;
  return (
    <section className="joints" aria-label="Joints">
      <header className="panel-head">
        <h3>Joints</h3>
        {live ? (
          <span className="live-note">Live from ROS</span>
        ) : (
          <div className="button-row">
            <button type="button" className="button small" onClick={onHome}>
              <Home aria-hidden /> Home
            </button>
            <button type="button" className="button small" onClick={onRandomize}>
              <Shuffle aria-hidden /> Randomize pose
            </button>
          </div>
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
            disabled={live}
            onChange={(e) => onChange(name, Number(e.target.value))}
          />
        </label>
      ))}
    </section>
  );
}
