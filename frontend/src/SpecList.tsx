import type { RobotConfig } from "./api";
import { knownSpecs } from "./specs";

export function SpecList({ robot }: { robot: RobotConfig }) {
  const specs = knownSpecs(robot);
  if (specs.length === 0) return null;
  return (
    <dl className="spec-list">
      {specs.map(({ label, value }) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
