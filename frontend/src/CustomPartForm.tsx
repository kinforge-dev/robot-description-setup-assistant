import { Upload, X } from "lucide-react";
import { useEffect, useMemo, useState, type FormEvent } from "react";
import type { PartType } from "./api";
import {
  CustomPartError,
  addFrame,
  liftArm,
  MESH_TYPES,
  mountingSide,
  newId,
  readArm,
  SIDE_DOWN,
  SIDES,
  type Side,
  type ArmFile,
  type CustomFile,
  type CustomPart,
  type Vec3,
} from "./custom";
import { DropZone } from "./DropZone";
import { meshBox, readMesh, snapArm, type ArmSnap } from "./customMesh";

const UNITS = [
  { label: "Millimetres", scale: 0.001 },
  { label: "Centimetres", scale: 0.01 },
  { label: "Metres", scale: 1 },
  { label: "Inches", scale: 0.0254 },
];

const WHAT: Record<PartType, string> = {
  arm: "arm",
  end_effector: "gripper or tool",
  base: "base",
};

const DEG = Math.PI / 180;
/** The flange choice for a frame on the end face of the last link. */
const SNAPPED = "\u0000snapped";
const round = (n: number) => Math.round(n * 10) / 10;
const nums = (v: string[]) => v.map(Number) as Vec3;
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
  const [file, setFile] = useState<File | null>(null);
  const [mesh, setMesh] = useState<import("three").Object3D | null>(null);
  const [name, setName] = useState("");
  const [scale, setScale] = useState(0.001);
  const [turn, setTurn] = useState(["0", "0", "0"]);
  const [center, setCenter] = useState(true);
  const [mount, setMount] = useState(["0", "0", "0"]);
  const [mountTurn, setMountTurn] = useState(["0", "0", "0"]);
  const [mass, setMass] = useState("0");
  const [error, setError] = useState("");
  const [side, setSide] = useState<Side | "auto">("auto");

  // The side nearest the origin of the file is the one that is mounted, as CAD programs do it.
  const detected = useMemo(() => {
    if (!mesh) return "-z" as Side;
    const raw = meshBox(mesh, 1, [0, 0, 0]);
    return mountingSide(raw.min.toArray() as Vec3, raw.max.toArray() as Vec3);
  }, [mesh]);
  const down = side === "auto" ? detected : side;
  // That side faces down: onto the flange, or onto the floor.
  useEffect(() => {
    setTurn(SIDE_DOWN[down].map((r) => String(round(r / DEG))));
  }, [down, mesh]);

  // A COLLADA file says its unit itself (<unit>), and RViz and the 3D view use it.
  const dae = !!file && file.name.toLowerCase().endsWith(".dae");
  useEffect(() => {
    if (dae) setScale(1);
  }, [dae]);
  useEffect(() => {
    if (!file) return;
    let current = true;
    readMesh(file.name, file).then(
      (object) => current && (setMesh(object), setError("")),
      (e: Error) => current && (setMesh(null), setError(e.message)),
    );
    return () => {
      current = false;
    };
  }, [file]);

  // The mesh in the link: its box, and where it goes.
  const turnKey = turn.join(" ");
  const box = useMemo(
    () => (mesh ? meshBox(mesh, scale, nums(turnKey.split(" ")).map((d) => d * DEG) as Vec3) : null),
    [mesh, scale, turnKey],
  );
  // The snap fills the offset in; the user can change it afterwards.
  const [offset, setOffset] = useState(["0", "0", "0"]);
  const snapKey =
    box && center
      ? [-(box.min.x + box.max.x) / 2, -(box.min.y + box.max.y) / 2, -box.min.z]
          .map((m) => String(round(m * 1000)))
          .join(" ")
      : "0 0 0";
  useEffect(() => setOffset(snapKey.split(" ")), [snapKey]);
  const shift = nums(offset).map((mm) => mm / 1000) as Vec3;
  const size: Vec3 = box ? [box.max.x - box.min.x, box.max.y - box.min.y, box.max.z - box.min.z] : [0, 0, 0];
  const top = (): string[] =>
    box
      ? [
          round(((box.min.x + box.max.x) / 2 + shift[0]) * 1000),
          round(((box.min.y + box.max.y) / 2 + shift[1]) * 1000),
          round((box.max.z + shift[2]) * 1000),
        ].map(String)
      : ["0", "0", "0"];
  const topKey = box ? top().join(" ") : "";
  // A new file, unit, turn or centring starts the frame at the top again.
  useEffect(() => {
    if (topKey) setMount(topKey.split(" "));
  }, [topKey]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!file || !box) return;
    const meshName = file.name;
    onAdd({
      id: newId(name),
      type,
      name: name.trim() || meshName,
      files: [{ path: meshName, data: file }],
      mesh: meshName,
      scale,
      meshXyz: shift,
      meshRpy: nums(turn).map((d) => d * DEG) as Vec3,
      mountXyz: nums(mount).map((mm) => mm / 1000) as Vec3,
      mountRpy: nums(mountTurn).map((d) => d * DEG) as Vec3,
      mass: Math.max(0, Number(mass) || 0),
      size,
      center: [
        (box.min.x + box.max.x) / 2 + shift[0],
        (box.min.y + box.max.y) / 2 + shift[1],
        (box.min.z + box.max.z) / 2 + shift[2],
      ],
    });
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
        {dae ? (
          <select value={1} disabled>
            <option value={1}>As the COLLADA file says</option>
          </select>
        ) : (
          <select value={scale} onChange={(e) => setScale(Number(e.target.value))}>
            {UNITS.map((u) => (
              <option key={u.label} value={u.scale}>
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
      {box && (
        <p className="custom-size">
          Size: {size.map((s) => round(s * 1000)).join(" × ")} mm
        </p>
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
