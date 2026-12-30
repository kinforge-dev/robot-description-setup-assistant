import { useEffect, type MutableRefObject } from "react";
import * as THREE from "three";
import type { URDFRobot } from "urdf-loader";
import type { Frame } from "./custom";
import { disposeObject3D } from "./materials";
import type { Stage } from "./stage";

/** Red, green and blue arrows for x, y and z, seen through the model. */
function axes(length: number): THREE.Group {
  const group = new THREE.Group();
  const directions: [THREE.Vector3, number][] = [
    [new THREE.Vector3(1, 0, 0), 0xe5484d],
    [new THREE.Vector3(0, 1, 0), 0x30a46c],
    [new THREE.Vector3(0, 0, 1), 0x3e63dd],
  ];
  for (const [direction, color] of directions) {
    const arrow = new THREE.ArrowHelper(direction, new THREE.Vector3(), length, color, length * 0.25, length * 0.12);
    arrow.traverse((o) => {
      const material = (o as THREE.Mesh).material as THREE.Material | undefined;
      if (material) {
        material.depthTest = false;
        material.transparent = true;
      }
      o.renderOrder = 10;
    });
    group.add(arrow);
  }
  group.userData.rdsaFrame = true;
  return group;
}

/** The arrows of these frames on the robot, while they are shown. */
export function useFrameArrows(
  robotRef: MutableRefObject<URDFRobot | null>,
  stageRef: MutableRefObject<Stage | null>,
  frames: Frame[] | undefined,
  loading: boolean,
  showFrames: boolean,
) {
  // A text, so that the same frames in a new list keep their arrows.
  const frameKey = JSON.stringify(frames ?? []);
  // After the model is in, so that the first view fits the robot and not the arrows.
  useEffect(() => {
    const robot = robotRef.current;
    if (loading || !robot || !showFrames) return;
    const added: THREE.Object3D[] = [];
    for (const { link, kind } of JSON.parse(frameKey) as Frame[]) {
      const at = robot.links[link];
      if (!at) continue;
      const helper = axes(kind === "flange" ? 0.12 : 0.07);
      at.add(helper);
      added.push(helper);
    }
    // The stage of then: gone if the viewer closes, as its effect ends first.
    const redraw = () => stageRef.current?.redraw();
    redraw();
    return () => {
      for (const helper of added) {
        helper.removeFromParent();
        disposeObject3D(helper);
      }
      redraw();
    };
  }, [robotRef, stageRef, frameKey, loading, showFrames]);
}
