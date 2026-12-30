/** The pose that the user set in the 3D view, written into the package that is downloaded. */
import type { Pose } from "./pose";
import { unzipFiles, zipFiles } from "./zip";

const POSE_FILE = /^[^/]+\/config\/pose\.yaml$/;

/** config/pose.yaml, as rdsa/rdsa/export writes it, with these positions. */
export function poseYaml(pose: Pose): string {
  const lines = Object.entries(pose).map(
    ([joint, value]) => `${JSON.stringify(joint)}: ${Number(value.toFixed(6))}`,
  );
  return (
    "# The pose that the window of sliders starts in: joint name: position, in rad or m.\n" +
    "# Joints that are not here start at zero, or at their limit nearest to zero.\n" +
    `${lines.length ? lines.join("\n") : "{}"}\n`
  );
}

/** The package with this pose. A package of an older release, without the file, stays as it is. */
export async function withPose(zip: Blob, pose: Pose): Promise<Blob> {
  const files: Record<string, Uint8Array | string> = await unzipFiles(
    new Uint8Array(await zip.arrayBuffer()),
  );
  const path = Object.keys(files).find((name) => POSE_FILE.test(name));
  if (!path) return zip;
  files[path] = poseYaml(pose);
  return zipFiles(files);
}
