/**
 * The example workcell (#328): a palletizing station with a conveyor, a camera, a pick on the
 * belt, a pallet and a pedestal with one arm, and a copy of the station beside it. Sizes are
 * round numbers for a layout, not the dimensions of a product.
 */
import { duplicate, emptyScene, type Scene, type Transform } from "./scene";
import { assemblyOf } from "./workcellModel";

const at = (x: number, y: number, z: number, yaw = 0): Transform => ({
  translation_m: [x, y, z],
  rpy_rad: [0, 0, yaw],
});

export function exampleScene(arm: string): Scene {
  const scene: Scene = {
    ...emptyScene("palletizing_cell"),
    entities: [
      { kind: "group", id: "station_a", parent: null, transform: at(0, 0, 0) },
      {
        kind: "fixture",
        id: "station_a_conveyor",
        role: "conveyor",
        parent: { entity: "station_a", frame: "origin" },
        transform: at(0, -0.9, 0),
        shape: { type: "box", size_m: [2.4, 0.5, 0.8] },
      },
      {
        kind: "sensor",
        id: "station_a_camera",
        sensor: "camera",
        extrinsics: "user_supplied",
        parent: { entity: "station_a_conveyor", frame: "top" },
        transform: { translation_m: [0.4, 0, 0.9], rpy_rad: [Math.PI, 0, 0] },
      },
      {
        kind: "target",
        id: "station_a_pick",
        parent: { entity: "station_a_conveyor", frame: "top" },
        transform: at(0.4, 0, 0.1),
      },
      {
        kind: "fixture",
        id: "station_a_pallet",
        role: "pallet",
        parent: { entity: "station_a", frame: "origin" },
        transform: at(0, 0.9, 0),
        shape: { type: "box", size_m: [1.2, 0.8, 0.144] },
      },
      {
        kind: "target",
        id: "station_a_place",
        parent: { entity: "station_a_pallet", frame: "top" },
        transform: at(0, 0, 0.3),
      },
      {
        kind: "fixture",
        id: "station_a_pedestal",
        role: "pedestal",
        parent: { entity: "station_a", frame: "origin" },
        transform: at(-0.9, 0, 0),
        shape: { type: "box", size_m: [0.5, 0.5, 0.6] },
        locked: true,
      },
      {
        kind: "robot",
        id: "station_a_arm",
        parent: { entity: "station_a_pedestal", frame: "top" },
        transform: at(0, 0, 0),
        assembly: assemblyOf({ arm }),
        prefix: "station_a_",
        namespace: "station_a",
      },
    ],
  };
  return duplicate(scene, "station_a", "station_b", at(0, 3.2, 0));
}
