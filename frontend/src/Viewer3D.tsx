import { Axis3d, Box, Expand, Focus, Grid3x3 } from "lucide-react";
import { useRef, useState, type MutableRefObject, type ReactNode } from "react";
import type { URDFRobot } from "urdf-loader";
import { JointControls } from "./JointControls";
import { DEFAULT_SOURCE, type LiveSource, type LiveState } from "./liveJoints";
import type { Frame } from "./custom";
import { useFrameArrows } from "./frameArrows";
import { homePose, randomPose, randomPoseNote, type Pose, type SavedPose } from "./pose";
import { useJointPose } from "./useJointPose";
import { useModel, visibleBox } from "./useModel";
import { useStage } from "./useStage";
import { LoadingModel, ViewerFrame } from "./ViewerFrame";

interface Viewer3DProps {
  urdfXml: string;
  meshBase: string;
  poseKey?: string; // the pose stays while this does, as when a gripper is added to an arm
  savedPose?: MutableRefObject<SavedPose | null>; // to keep it when the view closes
  live?: LiveState | null; // null while the user moves the joints
  source?: LiveSource; // of the live joints
  children?: ReactNode; // shown in the panel, above the joints
  frames?: Frame[]; // shown as red, green and blue arrows for x, y and z
}

/** A robot in 3D, with its joints in the panel. */
export function Viewer3D({
  urdfXml,
  meshBase,
  poseKey,
  savedPose,
  live,
  source = DEFAULT_SOURCE,
  children,
  frames,
}: Viewer3DProps) {
  const [showFrames, setShowFrames] = useState(true);
  const [showGrid, setShowGrid] = useState(true);
  const [showCollision, setShowCollision] = useState(false);
  // Collision geometry is loaded lazily — only after the user first asks for it.
  const [collisionEnabled, setCollisionEnabled] = useState(false);
  const mountRef = useRef<HTMLDivElement>(null);
  const stageRef = useStage(mountRef);
  // The robot of the model that is loading or shown, for the joints.
  const robotRef = useRef<URDFRobot | null>(null);
  const joints = useJointPose({ robotRef, stageRef, urdfXml, poseKey, savedPose, live, source });
  const { ranges, pose, poseNote, setPoseNote, status, show, moveAnyway } = joints;
  const { assemblyRef, loading, meshErrors } = useModel(stageRef, robotRef, {
    urdfXml,
    meshBase,
    reload: poseKey,
    collision: collisionEnabled,
    showGrid,
    showCollision,
    onRobot: joints.startRobot,
  });
  useFrameArrows(robotRef, stageRef, frames, loading, showFrames);

  const fitView = () => {
    if (assemblyRef.current) {
      stageRef.current?.fit(visibleBox(assemblyRef.current));
    }
  };

  /** A big move can leave the picture, so the camera follows. */
  const showWhole = (next: Pose) => {
    show(next);
    if (assemblyRef.current) {
      stageRef.current?.fit(visibleBox(assemblyRef.current), true);
    }
  };

  const toggleFullscreen = () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void mountRef.current?.closest(".viewer3d")?.requestFullscreen();
  };

  return (
    <ViewerFrame
      stage={
        <>
          <div ref={mountRef} className="viewer-canvas" />
          {loading && <LoadingModel />}
          {!loading && meshErrors.length > 0 && (
            <div className="viewer-mesh-warning" role="alert">
              {meshErrors.length === 1
                ? "1 mesh is"
                : `${meshErrors.length} meshes are`}{" "}
              missing: {meshErrors.join(", ")}
            </div>
          )}
          <div className="viewer-tools" role="toolbar" aria-label="View">
            <button type="button" onClick={fitView}>
              <Focus aria-hidden /> Fit view
            </button>
            <button
              type="button"
              aria-pressed={showGrid}
              onClick={() => setShowGrid((on) => !on)}
            >
              <Grid3x3 aria-hidden /> Grid
            </button>
            <button
              type="button"
              aria-pressed={showCollision}
              title="Show the collision shapes of the URDF. This does not look for collisions."
              onClick={() => {
                setCollisionEnabled(true);
                setShowCollision((on) => !on);
              }}
            >
              <Box aria-hidden /> Collision shapes
            </button>
            {frames && frames.length > 0 && (
              <button
                type="button"
                aria-pressed={showFrames}
                title="Where each part is mounted, and where the next one goes: red, green, blue = x, y, z"
                onClick={() => setShowFrames((on) => !on)}
              >
                <Axis3d aria-hidden /> Frames
              </button>
            )}
            <button type="button" onClick={toggleFullscreen}>
              <Expand aria-hidden /> Fullscreen
            </button>
          </div>
        </>
      }
      panel={
        <>
          {children}
          <JointControls
            ranges={ranges}
            pose={pose}
            live={status}
            note={poseNote}
            onAnyway={moveAnyway}
            onChange={(name, value) => show({ ...pose, [name]: value })}
            onHome={() => showWhole(homePose(ranges))}
            onRandomize={() => {
              if (!robotRef.current) return;
              const { pose: next, overlaps } = randomPose(robotRef.current, ranges);
              showWhole(next);
              setPoseNote(randomPoseNote(overlaps));
            }}
          />
        </>
      }
    />
  );
}
