import { Combine } from "lucide-react";
import type { RobotConfig } from "./api";
import { Modal } from "./Modal";
import { ModelView } from "./lazy";
import { REPOSITORY } from "./site";
import { SpecList } from "./SpecList";

interface RobotViewProps {
  robot: RobotConfig;
  onClose: () => void;
  onUseInAssembly: (robot: RobotConfig) => void;
}

/** The bug form on GitHub, with the robot in its title. */
function reportUrl(robot: RobotConfig): string {
  const query = new URLSearchParams({
    template: "bug.yml",
    title: `Model: ${robot.display_name} (${robot.id})`,
  });
  return `${REPOSITORY}/issues/new?${query}`;
}

/** One robot: the 3D view, its details, the download and the joints. */
export function RobotView({ robot, onClose, onUseInAssembly }: RobotViewProps) {
  const type = robot.type;
  return (
    <Modal
      onClose={onClose}
      title={robot.display_name}
      actions={
        type === "arm" && (
          <button
            type="button"
            className="button"
            onClick={() => onUseInAssembly(robot)}
          >
            <Combine aria-hidden /> Use in assembly
          </button>
        )
      }
    >
      <ModelView ids={{ [type]: robot.id }}>
        {robot.description && <p>{robot.description}</p>}
        <SpecList robot={robot} />
        <p className="robot-report">
          <a href={reportUrl(robot)} target="_blank" rel="noreferrer">
            Report a problem with this model
          </a>
        </p>
      </ModelView>
    </Modal>
  );
}
