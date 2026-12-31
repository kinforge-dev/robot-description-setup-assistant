// Commands the start screen offers to copy (#332): each argument reaches the program whole.
import { describe, expect, it } from "vitest";
import { inspectCommand, quotePath, shellQuote } from "../commands";

// Vitest runs in Node; the app's type check has no Node types, so the module is loaded by name.
const { execFileSync } = (await import(/* @vite-ignore */ ["node", "child_process"].join(":"))) as {
  execFileSync: (file: string, args: string[], options: { encoding: "utf8" }) => string;
};

/** The words bash passes to a program for this command line. */
const words = (line: string) =>
  execFileSync("bash", ["-c", `f() { printf '%s\\n' "$@"; }; HOME=/home/someone; f ${line}`], { encoding: "utf8" }).trimEnd().split("\n");

describe("commands to copy", () => {
  it("quotes spaces, quotes and shell characters, and leaves plain words alone", () => {
    expect(shellQuote("robot.urdf")).toBe("robot.urdf");
    expect(shellQuote("")).toBe("''");
    for (const arg of ["my arm", "it's", "a;rm -rf x", "$HOME", "`x`", "tab\there", "ünïcode dir", "*.urdf"]) expect(words(shellQuote(arg))).toEqual([arg]);
  });

  it("keeps a leading ~/ expandable and the rest one word", () => {
    expect(quotePath("~/robots/my arm")).toBe("~/'robots/my arm'");
    expect(words(quotePath("~/robots/my arm"))).toEqual(["/home/someone/robots/my arm"]);
  });

  it("writes an inspect command a shell reads as intended", () => {
    const line = inspectCommand("/data/Robot Files/o'brien", "arm v2.urdf");
    expect(line).toBe(`rdsa --input '/data/Robot Files/o'\\''brien' inspect --set 'path=arm v2.urdf'`);
    expect(words(line)).toEqual(["rdsa", "--input", "/data/Robot Files/o'brien", "inspect", "--set", "path=arm v2.urdf"]);
    expect(inspectCommand("", "")).toBe("rdsa --input . inspect --set path=.");
  });
});
