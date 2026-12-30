import * as THREE from "three";
import { describe, expect, it, vi } from "vitest";
import { disposeObject3D } from "../materials";
import { KEEP_MESHES, keptMesh } from "../meshCache";

function scene() {
  const group = new THREE.Group();
  group.add(new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshStandardMaterial()));
  return group;
}

describe("keptMesh (#196)", () => {
  it("loads a mesh once and gives each model a copy of its own", async () => {
    const load = vi.fn(async () => scene());
    const [a, b] = await Promise.all([keptMesh("a.glb", load), keptMesh("a.glb", load)]);
    expect(load).toHaveBeenCalledTimes(1);
    expect(a).not.toBe(b);
    const [meshA, meshB] = [a, b].map((o) => o.children[0] as THREE.Mesh);
    expect(meshA.geometry).toBe(meshB.geometry); // the parsed data, once
    expect(meshA.material).not.toBe(meshB.material); // each model sets up its own
  });

  it("keeps the mesh when a model that used it goes", async () => {
    const load = vi.fn(async () => scene());
    const first = await keptMesh("b.glb", load);
    // Frees only what the graphics card holds. three.js sends it there again when needed.
    disposeObject3D(first);
    const again = await keptMesh("b.glb", load);
    expect(load).toHaveBeenCalledTimes(1);
    expect((again.children[0] as THREE.Mesh).geometry.attributes.position.count).toBeGreaterThan(0);
  });

  it("loads again after a failure", async () => {
    const load = vi.fn().mockRejectedValueOnce(new Error("503")).mockResolvedValue(scene());
    await expect(keptMesh("c.glb", load)).rejects.toThrow("503");
    await keptMesh("c.glb", load);
    expect(load).toHaveBeenCalledTimes(2);
  });

  it(`keeps at most ${KEEP_MESHES} meshes, the most recently used`, async () => {
    const load = vi.fn(async () => scene());
    await keptMesh("first.glb", load);
    for (let n = 0; n < KEEP_MESHES; n++) await keptMesh(`m${n}.glb`, load);
    load.mockClear();
    await keptMesh("first.glb", load);
    expect(load).toHaveBeenCalledTimes(1);
  });
});
