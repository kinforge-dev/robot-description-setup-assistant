import { Focus, Grid3x3 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { buildScene, entityHit, type SceneStatus } from "./designerScene";
import { disposeObject3D } from "./materials";
import type { RobotDefinition } from "./robotDefinition";
import { useStage } from "./useStage";
import { visibleBox } from "./useModel";

interface Props {
  definition: RobotDefinition;
  /** Shown instead while an edit is previewed and not applied. */
  preview: RobotDefinition | null;
  selected: string;
  hidden: ReadonlySet<string>;
  isolated: string | null;
  meshes: ReadonlyMap<string, Uint8Array>;
  onSelect: (id: string) => void;
  labelOf: (id: string) => string;
}

/** A click, not the end of a drag that turned the camera. */
const CLICK_PX = 4;

/** The definition in 3D at its reference pose. A click on a link, joint or frame selects it. */
export function DesignerViewport({ definition, preview, selected, hidden, isolated, meshes, onSelect, labelOf }: Props) {
  const mountRef = useRef<HTMLDivElement>(null);
  const stageRef = useStage(mountRef);
  const rootRef = useRef<THREE.Group | null>(null);
  const [status, setStatus] = useState<SceneStatus>({ unplaced: [], meshesShown: 0, meshesMissing: [] });
  const [showGrid, setShowGrid] = useState(true);
  // The component the camera was last fitted to: a new one is fitted once, an edit is not.
  const fitted = useRef<string | null>(null);
  const shown = preview ?? definition;

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    const { root, status: next } = buildScene(shown, { selected, hidden, isolated, meshes });
    stage.scene.add(root);
    rootRef.current = root;
    setStatus(next);
    let frame = 0;
    if (fitted.current !== shown.id) {
      // After the layout has given the canvas its size: a fit before that misses on a phone.
      frame = requestAnimationFrame(() => {
        fitted.current = shown.id;
        stage.fit(visibleBox(root));
      });
    }
    stage.redraw();
    return () => {
      cancelAnimationFrame(frame);
      root.removeFromParent();
      disposeObject3D(root);
      if (rootRef.current === root) rootRef.current = null;
    };
  }, [shown, selected, hidden, isolated, meshes, stageRef]);

  useEffect(() => stageRef.current?.showGrid(showGrid), [showGrid, stageRef]);

  useEffect(() => {
    const stage = stageRef.current;
    const canvas = stage?.canvas;
    if (!stage || !canvas || !stage.camera) return;
    let down: { x: number; y: number } | null = null;
    const onDown = (e: PointerEvent) => (down = { x: e.clientX, y: e.clientY });
    const onUp = (e: PointerEvent) => {
      if (!down || Math.hypot(e.clientX - down.x, e.clientY - down.y) > CLICK_PX || !rootRef.current) return;
      const box = canvas.getBoundingClientRect();
      const ndc = new THREE.Vector2(((e.clientX - box.left) / box.width) * 2 - 1, -((e.clientY - box.top) / box.height) * 2 + 1);
      const ray = new THREE.Raycaster();
      ray.params.Line = { threshold: 0.01 };
      ray.setFromCamera(ndc, stage.camera!);
      const id = entityHit(ray.intersectObject(rootRef.current, true));
      if (id) onSelect(id);
    };
    canvas.addEventListener("pointerdown", onDown);
    canvas.addEventListener("pointerup", onUp);
    return () => {
      canvas.removeEventListener("pointerdown", onDown);
      canvas.removeEventListener("pointerup", onUp);
    };
  }, [stageRef, onSelect]);

  const fit = () => {
    if (rootRef.current) stageRef.current?.fit(visibleBox(rootRef.current));
  };
  const partial = status.unplaced.length + status.meshesMissing.length;

  return (
    <section className="designer-viewport" aria-label="3D view">
      <div ref={mountRef} className="viewer-canvas" />
      <p className="sr-only" aria-live="polite">
        Selected in the 3D view: {labelOf(selected)}
      </p>
      {preview && (
        <div className="designer-preview-badge" role="status">
          Preview of an edit, not applied. Enter applies it, Escape cancels.
        </div>
      )}
      {partial > 0 && (
        <details className="designer-partial">
          <summary>
            Partial geometry: {partial} {partial === 1 ? "item is" : "items are"} not drawn
          </summary>
          <ul>
            {status.unplaced.map((id) => (
              <li key={id}>
                <button type="button" className="link-button" onClick={() => onSelect(id)}>
                  {labelOf(id)}
                </button>{" "}
                has no known place yet (an origin or transform is unknown)
              </li>
            ))}
            {status.meshesMissing.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
        </details>
      )}
      <div className="viewer-tools" role="toolbar" aria-label="View">
        <button type="button" onClick={fit} title="Reset the camera to show the whole component">
          <Focus aria-hidden /> Reset camera
        </button>
        <button type="button" aria-pressed={showGrid} onClick={() => setShowGrid((on) => !on)}>
          <Grid3x3 aria-hidden /> Grid
        </button>
      </div>
    </section>
  );
}
