import { useEffect, useRef, type RefObject } from "react";
import { createStage, type Stage } from "./stage";

/** One 3D stage for as long as the viewer is open, not one for each model (#196). */
export function useStage(mountRef: RefObject<HTMLDivElement>) {
  const stageRef = useRef<Stage | null>(null);
  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return;
    const stage = createStage(mount);
    stageRef.current = stage;
    return () => {
      stage.dispose();
      stageRef.current = null;
    };
  }, [mountRef]);
  return stageRef;
}
