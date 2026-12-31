/**
 * The workcell designer (#328): stations, robot instances, fixtures, sensor frames and task
 * poses in one world, over the scene contract of #263. Every placement is a number in a field
 * or a step of a button, so a keyboard does all that a mouse does. The scene stays in this
 * browser until it is saved as a file.
 */
import {
  CircleAlert,
  Copy,
  Download,
  FolderOpen,
  Lock,
  Plus,
  Redo2,
  Trash2,
  TriangleAlert,
  Undo2,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { fetchUrdf, filterRobots, reason, saveFile, type PartIds, type RobotConfig } from "./api";
import { cellUrdf } from "./cellUrdf";
import type { Frame } from "./custom";
import {
  capabilities,
  descendants,
  EXTRINSICS,
  framesOf,
  inventory,
  ROLES,
  validateScene,
  WORLD,
  type Diagnostic,
  type Entity,
  type Fixture,
  type Role,
  type Scene,
  type Transform,
} from "./scene";
import { browserMeshUri, keepSceneMesh, loadSceneMeshes } from "./sceneMeshes";
import { BASE, HOSTED } from "./site";
import { Viewer3D } from "./Viewer3D";
import { ViewerFrame } from "./ViewerFrame";
import {
  addEntity,
  addFixture,
  addRobot,
  duplicateStation,
  find,
  isLocked,
  metres,
  mm,
  nudge,
  partsOf,
  readNumber,
  redo,
  remove,
  rename,
  setParent,
  setTransform,
  shown,
  snap,
  start,
  STORAGE_KEY,
  transformOf,
  undo,
  update,
  withMesh,
  type Workcell as State,
} from "./workcellModel";
import { exampleScene } from "./workcellExample";

const MESH_BASE = HOSTED ? `${BASE}meshes` : "/meshes";
const KIND_LABEL: Record<Entity["kind"], string> = {
  group: "Station",
  robot: "Robot",
  fixture: "Fixture",
  sensor: "Sensor",
  target: "Task pose",
};
const STEPS = [0, 1, 5, 10, 50, 100]; // mm; 0 is no snap

function loadState(): State {
  try {
    const text = localStorage.getItem(STORAGE_KEY);
    if (text) return start(JSON.parse(text) as Scene);
  } catch {
    // A broken copy in the browser: start empty rather than not at all.
  }
  return start();
}

interface Resolved {
  urdf?: string;
  error?: string;
}

/** Each robot's URDF from the app or the website, by its parts. */
function useRobotUrdfs(scene: Scene): Record<string, Resolved> {
  const [byKey, setByKey] = useState<Record<string, Resolved>>({});
  const keys = scene.entities.flatMap((e) => {
    if (e.kind !== "robot") return [];
    const ids = partsOf(e.assembly);
    return ids ? [JSON.stringify(ids)] : [];
  });
  const wanted = [...new Set(keys)].sort().join("|");
  useEffect(() => {
    let live = true;
    for (const key of wanted ? wanted.split("|") : []) {
      if (byKey[key]) continue;
      setByKey((old) => ({ ...old, [key]: {} }));
      fetchUrdf(JSON.parse(key) as PartIds).then(
        (answer) => live && setByKey((old) => ({ ...old, [key]: { urdf: answer.urdf_xml } })),
        (error) => live && setByKey((old) => ({ ...old, [key]: { error: reason(error) } })),
      );
    }
    return () => {
      live = false;
    };
    // byKey is read to skip what is there; fetching again for each answer would loop.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wanted]);
  const out: Record<string, Resolved> = {};
  for (const e of scene.entities) {
    if (e.kind !== "robot") continue;
    const ids = partsOf(e.assembly);
    out[e.id] = ids
      ? (byKey[JSON.stringify(ids)] ?? {})
      : { error: "its assembly has parts this page does not join; compose it with the app or MCP" };
  }
  return out;
}

export function Workcell() {
  const [state, setState] = useState<State>(loadState);
  const [available, setAvailable] = useState<Set<string>>(new Set());
  const [arms, setArms] = useState<RobotConfig[]>([]);
  const [grippers, setGrippers] = useState<RobotConfig[]>([]);
  const [note, setNote] = useState("");
  const [step, setStep] = useState(10);
  const openRef = useRef<HTMLInputElement>(null);
  const { scene, selected } = state;

  useEffect(() => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(scene));
  }, [scene]);
  useEffect(() => {
    loadSceneMeshes().then(setAvailable, () => setAvailable(new Set()));
    filterRobots({ type: "arm" }).then(setArms, () => setArms([]));
    filterRobots({ type: "end_effector" }).then(setGrippers, () => setGrippers([]));
  }, []);

  const robots = useRobotUrdfs(scene);
  const problems = useMemo(() => validateScene(scene, available), [scene, available]);
  const blocked = problems.some((d) => d.severity === "error");
  const cell = useMemo(() => {
    if (blocked) return null;
    const urdfs = Object.fromEntries(
      Object.entries(robots).flatMap(([id, r]) => (r.urdf ? [[id, r.urdf]] : [])),
    );
    return cellUrdf(scene, urdfs, browserMeshUri);
  }, [scene, robots, blocked]);
  const all = [...problems, ...(cell?.diagnostics ?? [])].filter(
    (d) => d.code !== "SCENE_ROBOT_UNRESOLVED" || !robots[d.entity ?? ""] || robots[d.entity ?? ""].error,
  );
  const flagged = new Set(all.filter((d) => d.severity === "error").map((d) => entityOf(scene, d)));
  const frames: Frame[] = scene.entities.flatMap((e) =>
    e.kind === "sensor" || e.kind === "target"
      ? [{ link: e.id, kind: e.kind === "target" ? ("flange" as const) : ("mount" as const) }]
      : [],
  );

  const apply = (next: State) => {
    setState(next);
    setNote("");
  };
  const onKey = (event: React.KeyboardEvent) => {
    const target = event.target as HTMLElement;
    if (target.tagName === "INPUT" || target.tagName === "SELECT") return;
    const mod = event.ctrlKey || event.metaKey;
    if (mod && event.key.toLowerCase() === "z") {
      event.preventDefault();
      apply(event.shiftKey ? redo(state) : undo(state));
    } else if (mod && event.key.toLowerCase() === "y") {
      event.preventDefault();
      apply(redo(state));
    }
  };

  const save = () => {
    saveFile(new Blob([JSON.stringify(scene, null, 2) + "\n"], { type: "application/json" }), `${scene.id}.scene.json`);
  };
  const open = async (file: File) => {
    try {
      const data = JSON.parse(await file.text()) as Scene;
      if (data?.schema !== "rdsa.scene") throw new Error("it is not an rdsa.scene file");
      apply({ ...start(data), past: [...state.past, scene].slice(-100) });
      setNote(`Opened ${file.name}.`);
    } catch (error) {
      setNote(`${file.name} was not opened: ${reason(error)}`);
    }
  };
  const example = () => {
    const arm = preferredArm(arms);
    if (!arm) {
      setNote("The catalog's arms are not loaded yet.");
      return;
    }
    apply({ ...start(exampleScene(arm.id)), past: [...state.past, scene].slice(-100) });
  };
  const entity = find(scene, selected);

  return (
    <div className="workcell" onKeyDown={onKey}>
      <aside className="workcell-side" aria-label="Scene">
        <div className="workcell-tools" role="toolbar" aria-label="Scene actions">
          <button type="button" className="button small" onClick={() => apply(undo(state))} disabled={!state.past.length} title="Undo (Ctrl+Z)">
            <Undo2 aria-hidden /> Undo
          </button>
          <button type="button" className="button small" onClick={() => apply(redo(state))} disabled={!state.future.length} title="Redo (Ctrl+Shift+Z)">
            <Redo2 aria-hidden /> Redo
          </button>
          <button type="button" className="button small" onClick={() => openRef.current?.click()}>
            <FolderOpen aria-hidden /> Open
          </button>
          <input
            ref={openRef}
            type="file"
            accept=".json,application/json"
            hidden
            aria-label="Scene file"
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (file) void open(file);
            }}
          />
          <button type="button" className="button small" onClick={save}>
            <Download aria-hidden /> Save scene
          </button>
        </div>
        <AddMenu state={state} arms={arms} grippers={grippers} onApply={apply} onExample={example} />
        <h3 className="workcell-heading">TF tree</h3>
        <Tree scene={scene} selected={selected} flagged={flagged} onSelect={(id) => setState({ ...state, selected: id })} />
        {note && (
          <p className="notice" role="status">
            {note}
          </p>
        )}
      </aside>

      <section className="workcell-main" aria-label="Workcell">
        {cell && scene.entities.length ? (
          <Viewer3D urdfXml={cell.urdf} meshBase={MESH_BASE} frames={frames} />
        ) : (
          <ViewerFrame
            stage={
              <div className="workcell-empty">
                {blocked ? (
                  <p>
                    <CircleAlert aria-hidden /> The scene has problems: fix them to see it.
                  </p>
                ) : (
                  <p>Add a station, a fixture or a robot, or load the example.</p>
                )}
              </div>
            }
          />
        )}
        <Problems problems={all} scene={scene} onSelect={(id) => setState({ ...state, selected: id })} />
        <Exports scene={scene} cell={cell?.urdf ?? null} omitted={cell?.omitted ?? []} />
        <Inventory scene={scene} blocked={blocked} />
      </section>

      <aside className="workcell-inspector" aria-label="Inspector">
        {entity ? (
          <Inspector
            key={entity.id}
            state={state}
            entity={entity}
            arms={arms}
            grippers={grippers}
            step={step}
            onStep={setStep}
            onApply={apply}
            resolved={robots[entity.id]}
            problems={all.filter((d) => entityOf(scene, d) === entity.id)}
            onMesh={(mesh) => setAvailable((old) => new Set([...old, mesh]))}
          />
        ) : (
          <p className="pose-note">Select an entity in the tree to place it.</p>
        )}
      </aside>
    </div>
  );
}

/** The entity a problem is about, from its entity or its path. */
function entityOf(scene: Scene, d: Diagnostic): string | null {
  const at = /^entities\[(\d+)\]/.exec(d.path ?? "");
  if (at) return scene.entities[Number(at[1])]?.id ?? null;
  return d.entity ?? null;
}

const PREFERRED = ["ur10e", "fanuc_lrmate200id", "abb_irb1200_7_70", "kuka_kr10_r1100_2"];
function preferredArm(arms: RobotConfig[]): RobotConfig | undefined {
  return PREFERRED.map((id) => arms.find((a) => a.id === id)).find(Boolean) ?? arms[0];
}

function AddMenu({
  state,
  arms,
  grippers,
  onApply,
  onExample,
}: {
  state: State;
  arms: RobotConfig[];
  grippers: RobotConfig[];
  onApply: (s: State) => void;
  onExample: () => void;
}) {
  const [role, setRole] = useState<Role>("conveyor");
  const [arm, setArm] = useState("");
  const [gripper, setGripper] = useState("");
  const chosenArm = arm || preferredArm(arms)?.id || "";
  return (
    <div className="workcell-add">
      <div className="workcell-row">
        <button type="button" className="button small" onClick={() => onApply(addEntity(state, "group"))}>
          <Plus aria-hidden /> Station
        </button>
        <button type="button" className="button small" onClick={() => onApply(addEntity(state, "sensor"))}>
          <Plus aria-hidden /> Sensor
        </button>
        <button type="button" className="button small" onClick={() => onApply(addEntity(state, "target"))}>
          <Plus aria-hidden /> Task pose
        </button>
        <button type="button" className="button small" onClick={onExample}>
          Load example
        </button>
      </div>
      <div className="workcell-row">
        <select aria-label="Fixture role" value={role} onChange={(e) => setRole(e.target.value as Role)}>
          {ROLES.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
        <button type="button" className="button small" onClick={() => onApply(addFixture(state, role))}>
          <Plus aria-hidden /> Fixture
        </button>
      </div>
      <div className="workcell-row">
        <select aria-label="Arm" value={chosenArm} onChange={(e) => setArm(e.target.value)}>
          {arms.map((a) => (
            <option key={a.id} value={a.id}>
              {a.display_name}
            </option>
          ))}
        </select>
        <select aria-label="Gripper" value={gripper} onChange={(e) => setGripper(e.target.value)}>
          <option value="">No gripper</option>
          {grippers.map((g) => (
            <option key={g.id} value={g.id}>
              {g.display_name}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="button small"
          disabled={!chosenArm}
          onClick={() => onApply(addRobot(state, { arm: chosenArm, ...(gripper && { end_effector: gripper }) }))}
        >
          <Plus aria-hidden /> Robot
        </button>
      </div>
    </div>
  );
}

function Tree({
  scene,
  selected,
  flagged,
  onSelect,
}: {
  scene: Scene;
  selected: string | null;
  flagged: Set<string | null>;
  onSelect: (id: string) => void;
}) {
  const children = (id: string | null) =>
    scene.entities.filter((e) => (e.parent?.entity ?? null) === id || (id === null && e.parent?.entity === WORLD));
  const shownIds = new Set<string>();
  const branch = (id: string | null, depth: number): ReactNode => {
    const items = children(id).filter((e) => !shownIds.has(e.id));
    if (!items.length) return null;
    return (
      <ul role={depth ? "group" : "tree"} aria-label={depth ? undefined : "TF tree"} className="workcell-tree">
        {items.map((e) => {
          shownIds.add(e.id);
          const bad = flagged.has(e.id);
          return (
            <li key={e.id} role="treeitem" aria-selected={e.id === selected} aria-invalid={bad || undefined}>
              <button type="button" className={`tree-item${e.id === selected ? " selected" : ""}${bad ? " invalid" : ""}`} onClick={() => onSelect(e.id)}>
                <span className={`kind ${e.kind}`}>{KIND_LABEL[e.kind]}</span>
                <span className="tree-name" title={e.id}>{e.id}</span>
                {e.parent && e.parent.frame !== "origin" && <span className="tree-frame">on {e.parent.frame}</span>}
                {isLocked(e) && <Lock aria-label="locked" className="tree-lock" />}
                {bad && <TriangleAlert aria-label="has a problem" className="tree-bad" />}
              </button>
              {branch(e.id, depth + 1)}
            </li>
          );
        })}
      </ul>
    );
  };
  if (!scene.entities.length) return <p className="pose-note">world (empty)</p>;
  const tree = branch(null, 0);
  // Entities in a loop or under a parent that is not there: listed, so that they can be fixed.
  const lost = scene.entities.filter((e) => !shownIds.has(e.id));
  return (
    <>
      <p className="tree-root">world</p>
      {tree}
      {lost.length > 0 && (
        <ul className="workcell-tree" aria-label="Not attached">
          {lost.map((e) => (
            <li key={e.id}>
              <button type="button" className={`tree-item invalid${e.id === selected ? " selected" : ""}`} aria-invalid onClick={() => onSelect(e.id)}>
                <span className={`kind ${e.kind}`}>{KIND_LABEL[e.kind]}</span>
                <span className="tree-name" title={e.id}>{e.id}</span>
                <TriangleAlert aria-label="not attached to world" className="tree-bad" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

function NumberField({
  label,
  value,
  unit,
  disabled,
  onCommit,
}: {
  label: string;
  value: number;
  unit: string;
  disabled?: boolean;
  onCommit: (v: number) => void;
}) {
  const [text, setText] = useState(String(value));
  const [bad, setBad] = useState(false);
  useEffect(() => {
    setText(String(value));
    setBad(false);
  }, [value]);
  const commit = () => {
    const v = readNumber(text);
    if (v === null) {
      setBad(true);
      return;
    }
    setBad(false);
    if (v !== value) onCommit(v);
  };
  return (
    <label className="workcell-number">
      <span>{label}</span>
      <input
        type="text"
        inputMode="decimal"
        value={text}
        disabled={disabled}
        aria-invalid={bad || undefined}
        aria-label={`${label} (${unit})`}
        onChange={(e) => setText(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => e.key === "Enter" && commit()}
      />
      <span className="unit">{unit}</span>
      {bad && (
        <span className="field-error" role="alert">
          a number in {unit}
        </span>
      )}
    </label>
  );
}

function Inspector({
  state,
  entity,
  arms,
  grippers,
  step,
  onStep,
  onApply,
  resolved,
  problems,
  onMesh,
}: {
  state: State;
  entity: Entity;
  arms: RobotConfig[];
  grippers: RobotConfig[];
  step: number;
  onStep: (s: number) => void;
  onApply: (s: State) => void;
  resolved?: Resolved;
  problems: Diagnostic[];
  onMesh: (sha: string) => void;
}) {
  const { scene } = state;
  const locked = isLocked(entity);
  const { xyz, rpy } = shown(entity.transform);
  const place = (nextXyz: number[], nextRpy: number[]) =>
    onApply(setTransform(state, entity.id, transformOf(nextXyz.map((v) => snap(v, step)), nextRpy)));
  const inside = new Set(descendants(scene, entity.id).map((e) => e.id));
  const parents = scene.entities.filter((e) => !inside.has(e.id));
  const parent = entity.parent ? find(scene, entity.parent.entity) : null;
  const [idText, setIdText] = useState(entity.id);
  const [offset, setOffset] = useState("3000");

  return (
    <div className="workcell-inspect">
      <h3>
        {KIND_LABEL[entity.kind]} <span className="mono">{entity.id}</span>
      </h3>
      {problems.map((d, i) => (
        <p key={i} className={`notice ${d.severity}`} role={d.severity === "error" ? "alert" : undefined}>
          {d.message}
          {d.next_action && <> {d.next_action}</>}
        </p>
      ))}
      <label className="workcell-field">
        <span>Id</span>
        <input
          value={idText}
          aria-label="Id"
          onChange={(e) => setIdText(e.target.value)}
          onBlur={() => onApply(rename(state, entity.id, idText.trim()))}
          onKeyDown={(e) => e.key === "Enter" && onApply(rename(state, entity.id, idText.trim()))}
        />
      </label>
      <div className="workcell-row">
        <label className="workcell-field">
          <span>Parent</span>
          <select
            aria-label="Parent"
            value={entity.parent?.entity ?? WORLD}
            onChange={(e) => {
              const id = e.target.value === WORLD ? null : e.target.value;
              const host = find(scene, id);
              const frame = host && framesOf(host).includes("top") ? "top" : "origin";
              onApply(setParent(state, entity.id, id, frame));
            }}
          >
            <option value={WORLD}>world</option>
            {parents.map((e) => (
              <option key={e.id} value={e.id}>
                {e.id}
              </option>
            ))}
          </select>
        </label>
        <label className="workcell-field">
          <span>Frame</span>
          <select
            aria-label="Parent frame"
            value={entity.parent?.frame ?? "origin"}
            disabled={!parent}
            onChange={(e) => onApply(setParent(state, entity.id, entity.parent!.entity, e.target.value))}
          >
            {(parent ? framesOf(parent) : ["origin"]).map((f) => (
              <option key={f} value={f}>
                {f}
              </option>
            ))}
          </select>
        </label>
      </div>

      <fieldset className="workcell-pose" disabled={locked}>
        <legend>
          Place in {entity.parent ? `${entity.parent.entity} ${entity.parent.frame}` : "world"}
        </legend>
        {locked && <p className="pose-note">Locked: it moves only with its parent.</p>}
        {(["x", "y", "z"] as const).map((axis, i) => (
          <div className="workcell-axis" key={axis}>
            <NumberField label={axis} unit="mm" value={xyz[i]} onCommit={(v) => place(xyz.map((o, j) => (j === i ? v : o)), rpy)} />
            <button type="button" className="button small" aria-label={`Move ${axis} by -${step || 1} mm`} onClick={() => onApply(nudge(state, entity.id, i as 0 | 1 | 2, -(step || 1)))}>
              −
            </button>
            <button type="button" className="button small" aria-label={`Move ${axis} by +${step || 1} mm`} onClick={() => onApply(nudge(state, entity.id, i as 0 | 1 | 2, step || 1))}>
              +
            </button>
          </div>
        ))}
        {(["roll", "pitch", "yaw"] as const).map((axis, i) => (
          <NumberField key={axis} label={axis} unit="deg" value={rpy[i]} onCommit={(v) => place(xyz, rpy.map((o, j) => (j === i ? v : o)))} />
        ))}
      </fieldset>
      <label className="workcell-field">
        <span>Snap</span>
        <select aria-label="Snap step" value={step} onChange={(e) => onStep(Number(e.target.value))}>
          {STEPS.map((s) => (
            <option key={s} value={s}>
              {s ? `${s} mm` : "off"}
            </option>
          ))}
        </select>
      </label>

      {entity.kind === "fixture" && <FixtureFields state={state} fixture={entity} onApply={onApply} onMesh={onMesh} />}
      {entity.kind === "robot" && (
        <RobotFields state={state} entity={entity} arms={arms} grippers={grippers} onApply={onApply} resolved={resolved} />
      )}
      {entity.kind === "sensor" && (
        <>
          <label className="workcell-field">
            <span>Sensor</span>
            <input aria-label="Sensor type" value={entity.sensor} onChange={(e) => onApply(update(state, entity.id, { sensor: e.target.value }))} />
          </label>
          <label className="workcell-field">
            <span>Extrinsics from</span>
            <select aria-label="Extrinsics from" value={entity.extrinsics} onChange={(e) => onApply(update(state, entity.id, { extrinsics: e.target.value as typeof entity.extrinsics }))}>
              {EXTRINSICS.map((x) => (
                <option key={x} value={x}>
                  {x.replace("_", " ")}
                </option>
              ))}
            </select>
          </label>
          <p className="pose-note">A frame only: no images, no plugin.</p>
        </>
      )}
      {entity.kind === "group" && (
        <div className="workcell-row">
          <NumberField label="Copy along y" unit="mm" value={Number(offset)} onCommit={(v) => setOffset(String(v))} />
          <button type="button" className="button small" onClick={() => onApply(duplicateStation(state, entity.id, [0, Number(offset), 0]))}>
            <Copy aria-hidden /> Duplicate station
          </button>
        </div>
      )}
      <button type="button" className="button small danger" onClick={() => onApply(remove(state, entity.id))}>
        <Trash2 aria-hidden /> Remove {inside.size > 1 ? `with ${inside.size - 1} attached` : ""}
      </button>
    </div>
  );
}

function FixtureFields({
  state,
  fixture,
  onApply,
  onMesh,
}: {
  state: State;
  fixture: Fixture;
  onApply: (s: State) => void;
  onMesh: (sha: string) => void;
}) {
  const [scale, setScale] = useState("0.001");
  const [frameName, setFrameName] = useState("");
  const set = (change: Partial<Fixture>) => onApply(update(state, fixture.id, change));
  const size = fixture.shape?.type === "box" ? fixture.shape.size_m.map(mm) : null;
  return (
    <div className="workcell-group">
      <label className="workcell-field">
        <span>Role</span>
        <select aria-label="Role" value={fixture.role} onChange={(e) => set({ role: e.target.value as Role })}>
          {ROLES.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
      </label>
      <label className="workcell-check">
        <input type="checkbox" checked={!!fixture.locked} onChange={(e) => set({ locked: e.target.checked })} /> Locked
      </label>
      {size && (
        <fieldset className="workcell-pose">
          <legend>Envelope (box, from the centre of its bottom)</legend>
          {(["length x", "width y", "height z"] as const).map((label, i) => (
            <NumberField
              key={label}
              label={label}
              unit="mm"
              value={size[i]}
              onCommit={(v) => {
                if (v <= 0) return;
                const next = [...size];
                next[i] = v;
                set({ shape: { type: "box", size_m: next.map(metres) as [number, number, number] } });
              }}
            />
          ))}
          <p className="pose-note">An approximation for layout and clearance, not the real shape and not safety-rated.</p>
        </fieldset>
      )}
      {fixture.mesh && (
        <p className="pose-note">
          Mesh <span className="mono">{fixture.mesh.file}</span> at {fixture.mesh.scale_to_m} m per unit, kept in this browser only.
        </p>
      )}
      <div className="workcell-row">
        <label className="workcell-field">
          <span>Units of the file</span>
          <select aria-label="Mesh units" value={scale} onChange={(e) => setScale(e.target.value)}>
            <option value="0.001">mm</option>
            <option value="0.01">cm</option>
            <option value="1">m</option>
            <option value="0.0254">inch</option>
          </select>
        </label>
        <label className="button small">
          Use my mesh
          <input
            type="file"
            accept=".stl,.obj,.dae"
            hidden
            aria-label="Fixture mesh"
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (!file) return;
              void keepSceneMesh(file, Number(scale)).then((mesh) => {
                onMesh(mesh.sha256);
                onApply(withMesh(state, fixture.id, mesh));
              });
            }}
          />
        </label>
      </div>
      <div className="workcell-row">
        <input aria-label="New frame name" placeholder="slot_1" value={frameName} onChange={(e) => setFrameName(e.target.value)} />
        <button
          type="button"
          className="button small"
          disabled={!/^[a-z][a-z0-9_]*$/.test(frameName) || frameName === "top" || frameName === "origin"}
          onClick={() => {
            set({ frames: { ...(fixture.frames ?? {}), [frameName]: { translation_m: [0, 0, 0], rpy_rad: [0, 0, 0] } as Transform } });
            setFrameName("");
          }}
        >
          <Plus aria-hidden /> Frame
        </button>
      </div>
      {Object.entries(fixture.frames ?? {}).map(([name, t]) => (
        <fieldset className="workcell-pose" key={name}>
          <legend>Frame {name}</legend>
          {(["x", "y", "z"] as const).map((axis, i) => (
            <NumberField
              key={axis}
              label={axis}
              unit="mm"
              value={mm(t.translation_m[i])}
              onCommit={(v) => {
                const xyz = [...t.translation_m] as [number, number, number];
                xyz[i] = metres(v);
                set({ frames: { ...fixture.frames, [name]: { ...t, translation_m: xyz } } });
              }}
            />
          ))}
        </fieldset>
      ))}
    </div>
  );
}

function RobotFields({
  state,
  entity,
  arms,
  grippers,
  onApply,
  resolved,
}: {
  state: State;
  entity: Extract<Entity, { kind: "robot" }>;
  arms: RobotConfig[];
  grippers: RobotConfig[];
  onApply: (s: State) => void;
  resolved?: Resolved;
}) {
  const ids = partsOf(entity.assembly);
  const set = (change: Partial<typeof entity>) => onApply(update(state, entity.id, change));
  return (
    <div className="workcell-group">
      {ids ? (
        <p className="pose-note">
          {arms.find((a) => a.id === ids.arm)?.display_name ?? ids.arm}
          {ids.end_effector && <> with {grippers.find((g) => g.id === ids.end_effector)?.display_name ?? ids.end_effector}</>}
        </p>
      ) : (
        <p className="pose-note">An assembly of its own parts: the app or MCP composes it.</p>
      )}
      {resolved?.error && (
        <p className="notice" role="alert">
          {resolved.error}
        </p>
      )}
      <label className="workcell-field">
        <span>TF prefix</span>
        <input aria-label="TF prefix" value={entity.prefix} onChange={(e) => set({ prefix: e.target.value })} />
      </label>
      <label className="workcell-field">
        <span>Namespace</span>
        <input aria-label="Namespace" value={entity.namespace} onChange={(e) => set({ namespace: e.target.value })} />
      </label>
      <p className="pose-note">Its joints are in the 3D view's panel, each with this prefix.</p>
    </div>
  );
}

function Problems({ problems, scene, onSelect }: { problems: Diagnostic[]; scene: Scene; onSelect: (id: string) => void }) {
  if (!problems.length) return null;
  return (
    <section className="workcell-panel" aria-label="Problems">
      <h3>Problems</h3>
      <ul className="workcell-problems">
        {problems.map((d, i) => {
          const id = entityOf(scene, d);
          return (
            <li key={i} className={d.severity}>
              <span className="mono">{d.code}</span> {d.message}
              {id && find(scene, id) && (
                <button type="button" className="link-button" onClick={() => onSelect(id)}>
                  Show {id}
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

const HOLDS = { whole_cell: "Whole cell", per_robot: "One robot at a time", unsupported: "Not supported" };

function Exports({ scene, cell, omitted }: { scene: Scene; cell: string | null; omitted: string[] }) {
  const rows = useMemo(() => (scene.entities.length ? capabilities(scene) : []), [scene]);
  if (!rows.length) return null;
  return (
    <section className="workcell-panel" aria-label="Export targets">
      <div className="workcell-row spread">
        <h3>Export targets</h3>
        <button
          type="button"
          className="button small"
          disabled={!cell}
          onClick={() => cell && saveFile(new Blob([cell], { type: "application/xml" }), `${scene.id}.urdf`)}
        >
          <Download aria-hidden /> Cell URDF
        </button>
      </div>
      <table className="workcell-table">
        <thead>
          <tr>
            <th scope="col">Target</th>
            <th scope="col">Holds</th>
            <th scope="col">Leaves out</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.target}>
              <th scope="row" className="mono">
                {r.target}
              </th>
              <td className={`holds ${r.holds}`}>{HOLDS[r.holds]}</td>
              <td>{r.omits.length ? r.omits.join("; ") : "nothing of this scene"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {omitted.length > 0 && (
        <details>
          <summary>What the cell URDF approximates ({omitted.length})</summary>
          <ul>
            {omitted.map((o) => (
              <li key={o}>{o}</li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

function Inventory({ scene, blocked }: { scene: Scene; blocked: boolean }) {
  const frames = useMemo(() => (blocked ? [] : inventory(scene)), [scene, blocked]);
  if (!frames.length) return null;
  return (
    <details className="workcell-panel">
      <summary>Frames in world ({frames.length})</summary>
      <table className="workcell-table">
        <thead>
          <tr>
            <th scope="col">TF frame</th>
            <th scope="col">Parent</th>
            <th scope="col">x, y, z (mm)</th>
          </tr>
        </thead>
        <tbody>
          {frames.map((f) => (
            <tr key={f.name}>
              <th scope="row" className="mono">
                {f.name}
              </th>
              <td className="mono">{f.parent}</td>
              <td className="mono">{f.xyz.map((v) => mm(v).toFixed(1)).join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}
