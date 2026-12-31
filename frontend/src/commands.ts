/**
 * Commands a page shows for a person to copy into a shell (#332). Every argument is quoted for
 * POSIX shells, so a folder with spaces or quotes in its name is passed as one argument.
 */

const PLAIN = /^[A-Za-z0-9_@%+=:,./-]+$/;

/** One argument for sh, bash or zsh: as it is when safe, else in single quotes. */
export function shellQuote(arg: string): string {
  if (arg === "") return "''";
  if (PLAIN.test(arg)) return arg;
  return `'${arg.replace(/'/g, `'\\''`)}'`;
}

/** A path: like shellQuote, but a leading ~/ stays outside the quotes so the shell expands it. */
export function quotePath(path: string): string {
  return path.startsWith("~/") && path.length > 2 ? `~/${shellQuote(path.slice(2))}` : shellQuote(path);
}

/** A command line from its words. */
export const commandLine = (words: string[]) => words.map(shellQuote).join(" ");

/** Inspect a URDF, a ROS 2 package folder or a package ZIP, read-only (rdsa inspect, #248). */
export function inspectCommand(folder: string, entry: string): string {
  return `rdsa --input ${quotePath(folder.trim() || ".")} inspect --set ${shellQuote(`path=${entry.trim() || "."}`)}`;
}

/** What RDSA can do on this computer: catalog, ROS, targets, output folder. */
export const CAPABILITIES_COMMAND = "rdsa capabilities";
