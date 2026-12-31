import { Upload, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import type { PartType } from "./api";
import {
  CustomPartError,
  addFrame,
  liftArm,
  MESH_TYPES,
  newId,
  readArm,
  SIDES,
  type Side,
  type ArmFile,
  type CustomFile,
  type CustomPart,
} from "./custom";
import { DropZone } from "./DropZone";
import { round, useMeshPart } from "./meshPart";
import { snapArm, type ArmSnap } from "./customMesh";

const UNITS = [
  { label: "Millimetres", unit: "mm" },
  { label: "Centimetres", unit: "cm" },
  { label: "Metres", unit: "m" },
  { label: "Inches", unit: "in" },
];

const WHAT: Record<PartType, string> = {
  arm: "arm",
  end_effector: "gripper or tool",
  base: "base",
};

/** The flange choice for a frame on the end face of the last link. */
const SNAPPED = "\u0000snapped";
const isMesh = (name: string) => MESH_TYPES.some((t) => name.toLowerCase().endsWith(t));

/** The path of a file below the folder the user picked, or its name. */
function relative(file: File): string {
  const path = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;
  // Without the picked folder itself, so that "ur5/meshes/a.stl" becomes "meshes/a.stl".
  return path.includes("/") ? path.split("/").slice(1).join("/") : path;
}

function Triple({
  label,
  unit,
  value,
  onChange,
}: {
  label: string;
  unit: string;
  value: string[];
  onChange: (value: string[]) => void;
}) {
  return (
    <fieldset className="custom-triple">
      <legend>
        {label} <span>({unit})</span>
      </legend>
      {["x", "y", "z"].map((axis, i) => (
        <label key={axis}>
          <span>{unit === "deg" ? ["roll", "pitch", "yaw"][i] : axis}</span>
          <input
            type="number"
            step="any"
            required
            value={value[i]}
            onChange={(e) => onChange(value.map((v, j) => (j === i ? e.target.value : v)))}
          />
        </label>
      ))}
    </fieldset>
  );
}

interface FormProps {
  type: PartType;
  onAdd: (part: CustomPart) => void;
  onCancel: () => void;
}

/** A gripper or a base: one mesh, where the next part goes, and the mass. */
function MeshForm({ type, onAdd, onCancel }: FormProps & { type: "end_effector" | "base" }) {
  const {
    file, setFile, mesh, name, setName, unit, setUnit, fileUnit, warnings, turn, setTurn,
    center, setCenter, mount, setMount, mountTurn, setMountTurn, mass, setMass, error, side,
    setSide, detected, box, offset, setOffset, size, part,
  } = useMeshPart(type);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const made = part();
    if (made) onAdd(made);
  };

  return (
    <form className="custom-form" onSubmit={submit} aria-label={`Add your own ${WHAT[type]}`}>
      <DropZone
        label="Mesh file"
        title="Drop a mesh here, or browse"
        hint="One STL, DAE or OBJ file"
        accept={MESH_TYPES.join(",")}
        required
        invalid={!!file && !mesh && !!error}
        files={file ? [file] : []}
        onFiles={([picked]) => {
          setFile(picked);
          if (!name) setName(picked.name.replace(/\.[^.]+$/, ""));
        }}
      />
      {error && (
        <p className="notice" role="alert">
          {error}
        </p>
      )}
      {/* Nothing to set until a mesh is read (#186). */}
      <fieldset className="custom-fields" disabled={!mesh}>
      <label>
        <span>Name</span>
        <input value={name} onChange={(e) => setName(e.target.value)} required />
      </label>
      <label>
        <span>Unit of the file</span>
        {fileUnit != null ? (
          <select value="file" disabled>
            <option value="file">As the COLLADA file says: 1 unit = {fileUnit} m</option>
          </select>
        ) : (
          <select value={unit ?? ""} required onChange={(e) => setUnit(e.target.value || null)}>
            {/* STL and OBJ files do not say their unit, so none is assumed (#293). */}
            <option value="">Choose the unit</option>
            {UNITS.map((u) => (
              <option key={u.unit} value={u.unit}>
                {u.label}
              </option>
            ))}
          </select>
        )}
      </label>
      <label>
        <span>{type === "base" ? "Side that stands on the floor" : "Side that goes on the flange"}</span>
        <select value={side} onChange={(e) => setSide(e.target.value as Side | "auto")}>
          <option value="auto">
            Snap: {SIDES.find((s) => s.value === detected)!.label}, the side nearest the origin
          </option>
          {SIDES.map((s) => (
            <option key={s.value} value={s.value}>
              {s.label}
            </option>
          ))}
        </select>
      </label>
      <Triple label="Turn the mesh" unit="deg" value={turn} onChange={setTurn} />
      <label className="custom-check">
        <input type="checkbox" checked={center} onChange={(e) => setCenter(e.target.checked)} />
        <span>
          {type === "base"
            ? "Snap: centre the mesh, standing on the floor"
            : "Snap: centre the mesh on the flange"}
        </span>
      </label>
      <Triple label="Mesh offset" unit="mm" value={offset} onChange={setOffset} />
      <Triple
        label={type === "base" ? "Where the arm goes" : "Tool point (TCP)"}
        unit="mm"
        value={mount}
        onChange={setMount}
      />
      <Triple label="Turn of that frame" unit="deg" value={mountTurn} onChange={setMountTurn} />
      <label>
        <span>Mass (kg, 0 if not known)</span>
        <input type="number" min="0" step="any" value={mass} onChange={(e) => setMass(e.target.value)} />
      </label>
      </fieldset>
      {mesh && !box && <p className="custom-size">Choose the unit of the file to see its size.</p>}
      {box && (
        <p className="custom-size">
          Size: {size.map((s) => round(s * 1000)).join(" × ")} mm
        </p>
      )}
      {mesh && warnings.length > 0 && (
        <ul className="custom-warnings" aria-label="About this mesh">
          {warnings.map((w) => (
            <li key={w.code + w.message}>{w.message}</li>
          ))}
        </ul>
      )}
      <div className="custom-actions">
        <button type="button" className="button" onClick={onCancel}>
          <X aria-hidden /> Cancel
        </button>
        <button type="submit" className="button primary" disabled={!box}>
          <Upload aria-hidden /> Add {WHAT[type]}
        </button>
      </div>
    </form>
  );
}

/** An arm: a URDF and its meshes, as files or as a folder. */
function ArmForm({ onAdd, onCancel }: FormProps) {
  const [files, setFiles] = useState<File[]>([]);
  const [text, setText] = useState("");
  const [arm, setArm] = useState<ArmFile | null>(null);
  const [name, setName] = useState("");
  const [flange, setFlange] = useState("");
  const [error, setError] = useState("");
  const [snap, setSnap] = useState<ArmSnap | null>(null);
  const [lift, setLift] = useState(true);

  useEffect(() => {
    if (!files.length) return;
    const urdfs = files.filter((f) => /\.urdf$/i.test(f.name));
    const xacros = files.filter((f) => /\.xacro$/i.test(f.name));
    if (urdfs.length !== 1) {
      setArm(null);
      setError(
        urdfs.length
          ? `pick one URDF file, not ${urdfs.length}`
          : xacros.length
            ? "the files have a xacro file but no URDF. Run `xacro robot.urdf.xacro > robot.urdf` and add the result"
            : "the files have no URDF file",
      );
      return;
    }
    let current = true;
    urdfs[0].text().then((text) => {
      if (!current) return;
      try {
        const read = readArm(text, "arm", files.filter((f) => isMesh(f.name)).map(relative));
        setText(text);
        setArm(read);
        setFlange(read.flange);
        setSnap(null);
        const meshes = new Map(files.filter((f) => isMesh(f.name)).map((f) => [relative(f), f]));
        // A last link with meshes has its frame in its joint: the gripper goes on its end face.
        snapArm(read.urdf, read.flange, read.root, "arm", meshes).then(
          (found) => {
            if (!current) return;
            setSnap(found);
            if (found.end) setFlange(SNAPPED);
          },
          () => undefined, // the meshes show the error when the arm is loaded
        );
        setError(
          read.missing.length
            ? `these meshes are not among the files: ${read.missing.join(", ")}`
            : "",
        );
        const robot = /<robot[^>]*\bname="([^"]+)"/.exec(text)?.[1];
        setName((old) => old || robot || urdfs[0].name.replace(/\.urdf$/i, ""));
      } catch (e) {
        setArm(null);
        setError(e instanceof CustomPartError ? e.message : String(e));
      }
    }, (e: unknown) => {
      if (!current) return;
      setArm(null);
      setError(`the URDF file cannot be read: ${String(e)}`);
    });
    return () => {
      current = false;
    };
  }, [files]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!arm || arm.missing.length) return;
    const byPath = new Map(files.map((f) => [relative(f), f]));
    // Again, with the id of the name that the user chose.
    const id = newId(name);
    const final = readArm(text, id, files.filter((f) => isMesh(f.name)).map(relative));
    const used: CustomFile[] = final.meshes.map((path) => ({ path, data: byPath.get(path)! }));
    let urdf = final.urdf;
    if (snap && lift && snap.lift) urdf = liftArm(urdf, id, snap.lift);
    let on = flange;
    if (snap && flange === SNAPPED) {
      on = `${id}_flange`;
      urdf = addFrame(urdf, final.flange, on, snap.flangeXyz, snap.flangeRpy);
    }
    onAdd({ id, type: "arm", name: name.trim() || "Arm", files: used, urdf, flange: on });
  };

  return (
    <form className="custom-form" onSubmit={submit} aria-label="Add your own arm">
      <p className="custom-hint">
        An arm needs its joints, so it comes as a URDF file with its meshes. Pick them all, or the
        folder of its package.
      </p>
      <DropZone
        label="URDF and mesh files"
        title="Drop the URDF and meshes, or browse"
        hint="One .urdf file with its STL, DAE or OBJ meshes"
        accept={[".urdf", ...MESH_TYPES].join(",")}
        multiple
        folder
        files={files}
        onFiles={setFiles}
      />
      {error && (
        <p className="notice" role="alert">
          {error}
        </p>
      )}
      {arm && (
        <>
          <label>
            <span>Name</span>
            <input value={name} onChange={(e) => setName(e.target.value)} required />
          </label>
          <label>
            <span>Flange: the link that the gripper goes on</span>
            <select value={flange} onChange={(e) => setFlange(e.target.value)}>
              {snap?.end && (
                <option value={SNAPPED}>
                  Snap: end face of {arm.flange}, on the axis of its joint (
                  {round(Math.hypot(...snap.flangeXyz) * 1000)} mm out)
                </option>
              )}
              {arm.links.map((link) => (
                <option key={link}>{link}</option>
              ))}
            </select>
          </label>
          {snap && snap.lift !== 0 && (
            <label className="custom-check">
              <input type="checkbox" checked={lift} onChange={(e) => setLift(e.target.checked)} />
              <span>
                Snap: stand the arm on its lowest point ({round(snap.lift * 1000)} mm{" "}
                {snap.lift > 0 ? "up" : "down"})
              </span>
            </label>
          )}
          <p className="custom-size">{arm.meshes.length} meshes found.</p>
        </>
      )}
      <div className="custom-actions">
        <button type="button" className="button" onClick={onCancel}>
          <X aria-hidden /> Cancel
        </button>
        <button type="submit" className="button primary" disabled={!arm || !!arm.missing.length}>
          <Upload aria-hidden /> Add arm
        </button>
      </div>
    </form>
  );
}

/** The user's own part, from files on this computer. They stay in this browser. */
export function CustomPartForm(props: FormProps) {
  const { type } = props;
  return type === "arm" ? <ArmForm {...props} /> : <MeshForm {...props} type={type} />;
}
