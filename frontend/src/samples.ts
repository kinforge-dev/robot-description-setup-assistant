/**
 * The sample components a first-time visitor can open in the Robot Designer (#332). All are
 * synthetic, made for RDSA and CC0-1.0 (public domain): no account, no download, no customer data.
 */
import example from "./designerExample.json";
import type { RobotDefinition } from "./robotDefinition";
import jaws from "./samples/jaws_85.json";
import missingCollision from "./samples/two_link_missing_collision.json";
import planar from "./samples/planar_two_link.json";
import planarMotion from "./samples/planar_two_link.trajectory.json";

export interface Sample {
  id: string;
  title: string;
  /** What it shows, in one sentence. */
  summary: string;
  definition: RobotDefinition;
  /** A problem it has on purpose, and how to fix it in the page. */
  known: { code: string; fix: string };
  /** A trajectory for the playground (#305), as the file's text. */
  motion?: { name: string; text: string };
}

export const SAMPLE_LICENSE = "Synthetic, made for RDSA, CC0-1.0 (public domain).";

export const SAMPLES: Sample[] = [
  {
    id: "two_link_arm",
    title: "Two-link arm",
    summary: "A small arm from a joint table: links, joints, a tool frame and traced values.",
    definition: example as unknown as RobotDefinition,
    known: { code: "DEFINITION_MISSING_UNIT", fix: "Select the diagnostic and choose mm for link1's mesh." },
  },
  {
    id: "jaws_85",
    title: "Parallel jaws, 85 mm",
    summary: "A gripper with mass and inertia: move the aperture slider and turn on the inertia layer.",
    definition: jaws as unknown as RobotDefinition,
    known: { code: "DEFINITION_MISSING_LIMIT", fix: "Give each finger joint its effort and velocity limit from the datasheet." },
  },
  {
    id: "two_link_missing_collision",
    title: "Two-link arm, collision file missing",
    summary: "A collision mesh that is not there: the page lists it and draws nothing in its place.",
    definition: missingCollision as unknown as RobotDefinition,
    known: { code: "Files to relink", fix: "Relink meshes/link1_collision.stl to a file of yours; the sample file itself is not changed." },
  },
  {
    id: "planar_two_link",
    title: "Planar two-link arm, with a motion",
    summary: "Play its recorded sweep in the Playground: it passes a singularity and a joint limit.",
    definition: planar as unknown as RobotDefinition,
    known: {
      code: "TRAJECTORY_TCP_MISMATCH",
      fix: "Open Playground, load the sample motion and follow the finding at sample 51: turn the elbow's axis around.",
    },
    motion: { name: "planar_two_link.trajectory.json", text: JSON.stringify(planarMotion) },
  },
];

/** The motion that comes with a sample definition, by its id. */
export const sampleMotion = (id: string) => SAMPLES.find((s) => s.definition.id === id)?.motion ?? null;
