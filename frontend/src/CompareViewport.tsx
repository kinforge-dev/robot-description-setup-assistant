/**
 * The 3D part of the comparison view (#313): both revisions at the same joint values, in one
 * view (overlay), side by side with one camera (split), or only what the selected change is
 * about (isolate). Selecting a change puts triads on its old and new frame, an arrow on every
 * frame it moved, and the camera on both.
 */
import { Focus, Grid3x3 } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import * as THREE from "three";
import type { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import type { URDFRobot } from "urdf-loader";
import {
  boxAround,
  highlight,
  inRoot,
  linkOf,
  linksUnder,
  LOOK,
  objectOf,
  offsetArrow,
  release,
  setJoints,
  showGeometry,
  triad,
  triadAt,
  type Side,
} from "./compareScene";
import { posesOf, type Change, type ModelDiff } from "./modelDiff";
import type { Stage } from "./stage";
import { useStage } from "./useStage";
import { visibleBox } from "./useModel";

export type Mode = "overlay" | "split" | "isolate";

export interface Layers {
  visual: boolean;
  collision: boolean;
}

interface Props {
  before: URDFRobot | null;
  after: URDFRobot | null;
  diff: ModelDiff | null;
  /** The selected change, its baseline and candidate names, and whether its pairing is a guess. */
  change: Change | null;
  ambiguous: boolean;
  /** Names on either side whose pairing is a guess: never drawn over each other. */
  unsure: { before: ReadonlySet<string>; after: ReadonlySet<string> };
  counterpart: (name: string) => string | null;
  mode: Mode;
  layers: Layers;
  joints: Record<string, number>;
  configuration: string;
  note?: string | null;
  /** Beside the note, such as a button that cancels a slow load. */
  noteAction?: ReactNode;
}

/** A turn from URDF's z up to three.js's y up, holding one revision or an overlay. */
function holder(): THREE.Group {
  const g = new THREE.Group();
  g.rotation.x = -Math.PI / 2;
  return g;
}

const controlsOf = (stage: Stage | null) => (stage?.orbit ?? null) as unknown as OrbitControls | null;

/** The second camera where the first is. */
function follow(a: Stage | null, b: Stage | null): void {
  const ca = controlsOf(a);
  const cb = controlsOf(b);
  if (!a?.camera || !b?.camera || !ca || !cb) return;
  const from = a.camera as THREE.PerspectiveCamera;
  const to = b.camera as THREE.PerspectiveCamera;
  to.position.copy(from.position);
  to.quaternion.copy(from.quaternion);
  to.near = from.near;
  to.far = from.far;
  to.updateProjectionMatrix();
  cb.target.copy(ca.target);
  cb.minDistance = ca.minDistance;
  cb.maxDistance = ca.maxDistance;
  cb.update();
  b.redraw();
}

export function CompareViewport(props: Props) {
  const { before, after, diff, change, ambiguous, unsure, mode, layers, joints, configuration } = props;
  const mainRef = useRef<HTMLDivElement>(null);
  const secondRef = useRef<HTMLDivElement>(null);
  const stageA = useStage(mainRef);
  const stageB = useStage(secondRef);
  const holders = useRef<Record<Side, THREE.Group | null>>({ before: null, after: null });
  const [showGrid, setShowGrid] = useState(true);
  const fittedFor = useRef<string>("");
  const counterpart = useRef(props.counterpart);
  counterpart.current = props.counterpart;
  const split = mode === "split";

  // Where each revision is: both on the first stage, or one on each.
  useEffect(() => {
    const a = stageA.current;
    const b = stageB.current;
    if (!a || !b) return;
    const made: THREE.Group[] = [];
    for (const [side, robot] of [["before", before], ["after", after]] as const) {
      if (!robot) continue;
      const g = holder();
      g.add(robot);
      (side === "after" && split ? b : a).scene.add(g);
      holders.current[side] = g;
      made.push(g);
    }
    a.redraw();
    b.redraw();
    return () => {
      for (const g of made) {
        // The robots belong to the page, which frees them; only the holder goes.
        for (const child of [...g.children]) g.remove(child);
        g.removeFromParent();
      }
      holders.current = { before: null, after: null };
      a.redraw();
      b.redraw();
    };
  }, [before, after, split, stageA, stageB]);

  // One camera for both halves of the split.
  useEffect(() => {
    const ca = controlsOf(stageA.current);
    const cb = controlsOf(stageB.current);
    const a = stageA.current;
    const b = stageB.current;
    if (!split || !ca || !cb || !a?.camera || !b?.camera) return;
    let busy = false;
    const copy = (from: OrbitControls, to: OrbitControls, fromCam: THREE.Camera, toCam: THREE.Camera, redraw: () => void) => () => {
      if (busy) return;
      busy = true;
      toCam.position.copy(fromCam.position);
      toCam.quaternion.copy(fromCam.quaternion);
      to.target.copy(from.target);
      to.update();
      redraw();
      busy = false;
    };
    const ab = copy(ca, cb, a.camera, b.camera, b.redraw);
    const ba = copy(cb, ca, b.camera, a.camera, a.redraw);
    ca.addEventListener("change", ab);
    cb.addEventListener("change", ba);
    ab();
    return () => {
      ca.removeEventListener("change", ab);
      cb.removeEventListener("change", ba);
    };
  }, [split, stageA, stageB]);

  // The same joint values on both.
  useEffect(() => {
    if (before) setJoints(before, joints);
    if (after) setJoints(after, joints);
    stageA.current?.redraw();
    stageB.current?.redraw();
  }, [before, after, joints, stageA, stageB]);

  // What the selected change is about, on each side.
  const focus = (() => {
    if (!change || ambiguous) return null;
    const name: Record<Side, string | null> = {
      before: change.code.endsWith("_ADDED") ? null : change.entity,
      after: change.code.endsWith("_REMOVED") ? null : (change.renamed_to ?? (change.code.endsWith("_ADDED") ? change.entity : counterpart.current(change.entity))),
    };
    return name;
  })();
  const focusKey = change ? `${change.code}|${change.entity}|${change.field ?? ""}|${change.role ?? ""}` : "";

  // Visibility and highlight, and in isolate only the links of the change.
  useEffect(() => {
    for (const [side, robot] of [["before", before], ["after", after]] as const) {
      if (!robot) continue;
      const name = focus?.[side] ?? null;
      const link = name ? linkOf(robot, change?.kind ?? "", name) : null;
      const moved = link ? (change?.kind === "joint" ? linksUnder(robot, link) : new Set([link])) : new Set<string>();
      // In one view, a guess is not drawn over the other side.
      const hide = mode === "split" ? null : (unsure[side] as ReadonlySet<string>);
      showGeometry(robot, { ...layers, only: mode === "isolate" && change ? moved : null, hide });
      highlight(robot, link ? new Set([link]) : new Set());
    }
    stageA.current?.redraw();
    stageB.current?.redraw();
    // focusKey stands for focus and change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [before, after, focusKey, ambiguous, mode, layers, unsure, stageA, stageB]);

  // Triads at the old and new frame, arrows for the frames it moved, and the camera on them.
  useEffect(() => {
    const a = stageA.current;
    const b = stageB.current;
    const hb = holders.current.before;
    const ha = holders.current.after;
    if (!a || !b || !before || !after || !hb || !ha) return;
    const size = Math.max(0.05, visibleBox(before).getSize(new THREE.Vector3()).length() * 0.05);
    const added: THREE.Object3D[] = [];
    const put = (g: THREE.Group, o: THREE.Object3D | null) => {
      if (!o) return;
      g.add(o);
      added.push(o);
    };
    const points: THREE.Vector3[] = [];
    const world = (g: THREE.Group, local: THREE.Vector3) => {
      g.updateMatrixWorld(true);
      points.push(local.clone().applyMatrix4(g.matrixWorld));
    };
    if (focus && change) {
      const at: Partial<Record<Side, THREE.Vector3>> = {};
      for (const [side, robot, g] of [["before", before, hb], ["after", after, ha]] as const) {
        const name = focus[side];
        const object = name ? objectOf(robot, name) : null;
        if (!object) continue;
        const m = inRoot(robot, object);
        const t = triad(size, side);
        t.applyMatrix4(m);
        put(g, t);
        at[side] = new THREE.Vector3().setFromMatrixPosition(m);
        world(g, at[side]!);
      }
      const impacts = diff ? posesOf(diff, change, configuration) : [];
      for (const p of impacts) {
        if (!p.before_xyz_m || !p.after_xyz_m) continue;
        put(hb, triadAt(p.before_xyz_m, p.before_quat, size, "before"));
        put(ha, triadAt(p.after_xyz_m, p.after_quat, size, "after"));
        for (const g of split ? [hb, ha] : [ha]) put(g, offsetArrow(p.before_xyz_m, p.after_xyz_m, size));
        world(hb, new THREE.Vector3(...p.before_xyz_m));
        world(ha, new THREE.Vector3(...p.after_xyz_m));
      }
      if (!impacts.length && at.before && at.after)
        for (const g of split ? [hb, ha] : [ha]) put(g, offsetArrow(at.before.toArray() as [number, number, number], at.after.toArray() as [number, number, number], size));
    }
    // The camera: on what the change is about, or on both robots once they are in.
    const key = `${focusKey}|${mode}|${configuration}|${before.uuid}|${after.uuid}`;
    if (fittedFor.current !== key) {
      fittedFor.current = key;
      const box = points.length ? boxAround(points, size * 3) : visibleBox(hb).union(visibleBox(ha));
      const keep = points.length > 0;
      // After the layout has sized both canvases; the second camera then follows the first.
      requestAnimationFrame(() => {
        a.fit(box, keep);
        if (split) follow(a, b);
      });
    }
    a.redraw();
    b.redraw();
    return () => {
      for (const o of added) release(o);
      a.redraw();
      b.redraw();
    };
    // focusKey stands for focus and change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [before, after, diff, focusKey, ambiguous, configuration, joints, mode, layers, stageA, stageB]);

  useEffect(() => {
    stageA.current?.showGrid(showGrid);
    stageB.current?.showGrid(showGrid);
  }, [showGrid, stageA, stageB]);

  const reset = () => {
    const hb = holders.current.before;
    const ha = holders.current.after;
    if (!hb && !ha) return;
    const box = new THREE.Box3();
    if (hb) box.union(visibleBox(hb));
    if (ha) box.union(visibleBox(ha));
    stageA.current?.fit(box);
    if (split) follow(stageA.current, stageB.current);
  };

  return (
    <section className={`designer-viewport compare-viewport${split ? " split" : ""}`} aria-label="3D comparison">
      <div className="compare-stages">
        <div className="compare-stage">
          <div ref={mainRef} className="viewer-canvas" />
          {split && <span className="compare-side-label">Before</span>}
        </div>
        <div className="compare-stage" hidden={!split}>
          <div ref={secondRef} className="viewer-canvas" />
          <span className="compare-side-label">After</span>
        </div>
      </div>
      <div className="compare-legend" aria-label="Legend">
        <span>
          <i className="swatch before" aria-hidden /> {LOOK.before.text}
        </span>
        <span>
          <i className="swatch after" aria-hidden /> {LOOK.after.text}
        </span>
        <span>
          <i className="swatch arrow" aria-hidden /> Arrow: from where a frame was to where it is
        </span>
        {layers.collision && (
          <span>
            <i className="swatch collision" aria-hidden /> Collision geometry
          </span>
        )}
        {mode !== "split" && (unsure.before.size > 0 || unsure.after.size > 0) && (
          <span>Links paired by a guess are left out here; Split shows them apart.</span>
        )}
      </div>
      {props.note && (
        <p className="designer-preview-badge compare-note" role="status">
          <span>{props.note}</span>
          {props.noteAction}
        </p>
      )}
      <div className="viewer-tools" role="toolbar" aria-label="View">
        <button type="button" onClick={reset} title="Show both revisions whole">
          <Focus aria-hidden /> Reset camera
        </button>
        <button type="button" aria-pressed={showGrid} onClick={() => setShowGrid((on) => !on)}>
          <Grid3x3 aria-hidden /> Grid
        </button>
      </div>
    </section>
  );
}
