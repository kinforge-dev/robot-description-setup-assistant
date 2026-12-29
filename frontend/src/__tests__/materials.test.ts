import * as THREE from "three";
import { describe, expect, it } from "vitest";
import { LINEAR_COLORS, prepareMaterials } from "../materials";

function shownColor(r: number, g: number, b: number, linear = false): string {
  const material = new THREE.MeshPhongMaterial();
  material.color.setRGB(r, g, b);
  const mesh = new THREE.Mesh(new THREE.BufferGeometry(), material);
  if (linear) mesh.userData[LINEAR_COLORS] = true;
  prepareMaterials(mesh);
  prepareMaterials(mesh); // a second run changes nothing
  return (mesh.material as unknown as THREE.MeshStandardMaterial).color.getHexString();
}

describe("prepareMaterials", () => {
  it("shows the colors of the robot file", () => {
    expect(shownColor(1, 0.4839, 0)).toBe("ff7b00"); // KUKA orange
  });

  it("leaves colors alone that are linear already", () => {
    const orange = new THREE.Color("#ff7b00");
    expect(shownColor(orange.r, orange.g, orange.b, true)).toBe("ff7b00");
  });

  it("shows pure screen colors as paint", () => {
    expect(shownColor(1, 1, 0)).toBe("f5bd12");
    expect(shownColor(0, 0, 1)).toBe("0b57a4");
    expect(shownColor(0, 0, 0.8)).toBe("0b57a4");
    expect(shownColor(33 / 255, 38 / 255, 191 / 255)).toBe("0b57a4");
    expect(shownColor(0.96, 0.25, 0.13)).toBe("f26a1b");
    expect(shownColor(1, 0, 0)).toBe("d0202e");
  });
});
