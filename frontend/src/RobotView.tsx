import { Combine } from "lucide-react";
import type { RobotConfig } from "./api";
import { Modal } from "./Modal";
import { ModelView } from "./ModelView";
import { SpecList } from "./SpecList";

interface RobotViewProps {
  robot: RobotConfig;
  onClose: () => void;
  onUseInAssembly: (robot: RobotConfig) => void;
}

/** One robot: the 3D view, its details, the download and the joints. */
export function RobotView({ robot, onClose, onUseInAssembly }: RobotViewProps) {
  const type = robot.type ?? "arm";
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
      </ModelView>
    </Modal>
  );
}
