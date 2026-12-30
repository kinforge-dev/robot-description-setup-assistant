import { describe, expect, it } from "vitest";

// The text of every file of the page, by its path from src/, such as "App.tsx".
const texts = Object.fromEntries(
  Object.entries(
    import.meta.glob<string>(["../*.ts", "../*.tsx"], {
      query: "?raw",
      import: "default",
      eager: true,
    }),
  ).map(([path, text]) => [path.slice(3), text]),
);

/** The modules that a file imports at once: not those of import(), not types only. */
function imports(text: string): string[] {
  return [...text.matchAll(/^import (?!type )[^;]*?from "([^"]+)";/gms)].map((m) => m[1]);
}

/** Every package that the first page loads, with the file that imports it. */
function packagesOf(entry: string): Map<string, string> {
  const found = new Map<string, string>();
  const seen = new Set<string>();
  const visit = (file: string) => {
    if (seen.has(file)) return;
    seen.add(file);
    for (const name of imports(texts[file])) {
      if (!name.startsWith("./")) {
        found.set(name, file);
        continue;
      }
      const next = [".ts", ".tsx", ""].map((end) => name.slice(2) + end).find((f) => f in texts);
      if (next) visit(next);
    }
  };
  visit(entry);
  return found;
}

describe("the first page (#195)", () => {
  it("loads no three.js: the 3D view brings it when it opens", () => {
    const packages = packagesOf("main.tsx");
    const heavy = [...packages].filter(([name]) => /^(three|urdf-loader)/.test(name));
    expect(heavy).toEqual([]);
    expect(packages.has("react")).toBe(true); // the walk works
    expect(packages.has("lucide-react")).toBe(true);
  });
});
