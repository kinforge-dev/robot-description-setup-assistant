import { Box, Check } from "lucide-react";
import { imageUrl, type RobotConfig } from "./api";
import { badgeDetail, DISCLAIMER, shortLabel, STATUS_WORDS } from "./compat";
import { specLine } from "./specs";

interface RobotCardProps {
  robot: RobotConfig;
  selected: boolean;
  onSelect: (id: string) => void;
}

export function RobotCard({ robot, selected, onSelect }: RobotCardProps) {
  const specs = specLine(robot);
  return (
    <button
      type="button"
      className="robot-card"
      aria-pressed={selected}
      onClick={() => onSelect(robot.id)}
    >
      <span className="robot-card-picture">
        {robot.custom ? (
          <Box className="robot-card-own" aria-hidden />
        ) : (
          <img
            src={imageUrl(robot.id)}
            alt=""
            loading="lazy"
            decoding="async"
            onError={(e) => {
              e.currentTarget.style.visibility = "hidden";
            }}
          />
        )}
      </span>
      <span className="robot-card-text">
        <span className="robot-card-name">{robot.display_name}</span>
        {robot.custom ? (
          <span className="robot-card-specs">Your own, in this browser</span>
        ) : (
          specs && <span className="robot-card-specs">{specs}</span>
        )}
        {!!robot.compatibility?.length && (
          <span className="robot-card-compat" title={DISCLAIMER}>
            {robot.compatibility.map((badge) => (
              <span
                key={badge.profile}
                className={`compat compat-${badge.status}`}
                title={badgeDetail(badge)}
              >
                <span aria-hidden>
                  {shortLabel(badge)} {STATUS_WORDS[badge.status]}
                </span>
                <span className="visually-hidden">{badgeDetail(badge)}</span>
              </span>
            ))}
          </span>
        )}
      </span>
      {selected && <Check className="robot-card-check" aria-hidden />}
    </button>
  );
}
