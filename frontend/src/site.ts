/** Where this page runs: next to its server, or as files on a website. */

/** The website has no server, so no ROS either. See docs/architecture.md. */
export const HOSTED = import.meta.env.MODE === "hosted";

/** What the addresses of files start with, such as "/" or "./". */
export const BASE = import.meta.env.BASE_URL;

export const REPOSITORY =
  "https://github.com/kinforge-dev/robot-description-setup-assistant";

/** The version of this release, such as "1.0.0". */
export const VERSION = __APP_VERSION__;
