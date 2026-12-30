import { describe, expect, it } from "vitest";
import { poseYaml, withPose } from "../packagePose";
import { unzipFiles, zipFiles } from "../zip";

const text = (data: Uint8Array) => new TextDecoder().decode(data);
const bytes = async (blob: Blob) => new Uint8Array(await blob.arrayBuffer());

describe("the pose in the package (#219)", () => {
  it("is YAML that joint_state_publisher reads, in rad and m", () => {
    expect(poseYaml({ joint_1: 0.5, "a b": -1 / 3 })).toBe(
      "# The pose that the window of sliders starts in: joint name: position, in rad or m.\n" +
        "# Joints that are not here start at zero, or at their limit nearest to zero.\n" +
        '"joint_1": 0.5\n"a b": -0.333333\n',
    );
    expect(poseYaml({})).toMatch(/\n\{\}\n$/);
  });

  it("replaces config/pose.yaml and keeps every other file", async () => {
    const zip = zipFiles({
      "ur3_bringup/config/pose.yaml": "{}\n",
      "ur3_bringup/urdf/ur3.urdf": "<robot/>",
    });
    const files = await unzipFiles(await bytes(await withPose(zip, { shoulder: 1 })));
    expect(text(files["ur3_bringup/config/pose.yaml"])).toContain('"shoulder": 1\n');
    expect(text(files["ur3_bringup/urdf/ur3.urdf"])).toBe("<robot/>");
  });

  it("leaves a package without that file as it is", async () => {
    const zip = zipFiles({ "old_bringup/urdf/old.urdf": "<robot/>" });
    expect(await withPose(zip, { shoulder: 1 })).toBe(zip);
  });
});
