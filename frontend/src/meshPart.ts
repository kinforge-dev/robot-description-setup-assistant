import { useEffect, useMemo, useState } from "react";
import type { Object3D } from "three";
import { mountingSide, newId, SIDE_DOWN, type MeshPart, type Side, type Vec3 } from "./custom";
import { meshBox, readMesh } from "./customMesh";

const DEG = Math.PI / 180;
export const round = (n: number) => Math.round(n * 10) / 10;
const nums = (v: string[]) => v.map(Number) as Vec3;

/**
 * What the form of a gripper or a base holds: the mesh file, how it is turned and moved, and
 * the frame for the next part. Numbers stay text while the user types them.
 */
export function useMeshPart(type: "end_effector" | "base") {
  const [file, setFile] = useState<File | null>(null);
  const [mesh, setMesh] = useState<Object3D | null>(null);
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

  /** The part, once the mesh is read. */
  const part = (): MeshPart | null => {
    if (!file || !box) return null;
    const meshName = file.name;
    return {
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
    };
  };

  return {
    file, setFile, mesh, name, setName, scale, setScale, turn, setTurn, center, setCenter,
    mount, setMount, mountTurn, setMountTurn, mass, setMass, error, side, setSide, detected,
    dae, box, offset, setOffset, size, part,
  };
}
