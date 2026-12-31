import * as THREE from "three";
import { ColladaLoader } from "three/examples/jsm/loaders/ColladaLoader.js";
import { describe, expect, it } from "vitest";

/**
 * #422: a COLLADA file that states its <unit> is scaled by the loader itself, so a URDF
 * <mesh scale> must not repeat it. The same one-triangle file as rdsa/test/test_package.py:
 * 200 units long, in millimetres when the file says so.
 */
const dae = (unit: string) => `<?xml version="1.0"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
 <asset>${unit}<up_axis>Z_UP</up_axis></asset>
 <library_geometries><geometry id="g"><mesh>
  <source id="p"><float_array id="pa" count="9">0 0 0 200 0 0 0 40 0</float_array>
   <technique_common><accessor source="#pa" count="3" stride="3">
    <param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/>
   </accessor></technique_common></source>
  <vertices id="v"><input semantic="POSITION" source="#p"/></vertices>
  <triangles count="1"><input semantic="VERTEX" source="#v" offset="0"/><p>0 1 2</p></triangles>
 </mesh></geometry></library_geometries>
 <library_visual_scenes><visual_scene id="s"><node id="n">
  <instance_geometry url="#g"/></node></visual_scene></library_visual_scenes>
 <scene><instance_visual_scene url="#s"/></scene>
</COLLADA>`;

const length = (text: string) => {
  const scene = new ColladaLoader().parse(text, "")!.scene;
  scene.updateMatrixWorld(true);
  return new THREE.Box3().setFromObject(scene).getSize(new THREE.Vector3()).length();
};

describe("the browser's COLLADA loader and the file's unit (#422)", () => {
  it("applies <unit meter> itself", () => {
    expect(length(dae('<unit meter="0.001" name="mm"/>'))).toBeCloseTo(Math.hypot(0.2, 0.04), 9);
  });
  it("reads a file without <unit> as metres, so the URDF scale must give its unit", () => {
    expect(length(dae(""))).toBeCloseTo(Math.hypot(200, 40), 6);
  });
});
