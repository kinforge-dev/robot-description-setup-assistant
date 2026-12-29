/** node compose_cli.js DATA < recipes.json: the models of all recipes, for compare.py. */
import { readFileSync } from "node:fs";
import { composeUrdf, defaultRecipe, packageFiles, zip } from "./compose.js";

const [data] = process.argv.slice(2);
const read = (path) => JSON.parse(readFileSync(path, "utf8"));
const templates = read(`${data}/templates.json`);
const parts = new Proxy({}, {
  get: (cache, id) => (typeof id === "string" ? (cache[id] ??= read(`${data}/parts/${id}.json`)) : undefined),
});

for (const { ids, offsets, prefix, change, zipped } of read(0)) {
  let answer;
  try {
    const recipe = { ...defaultRecipe(ids.map((id) => parts[id]), offsets, prefix), ...change };
    const started = performance.now();
    const urdf = composeUrdf(recipe, parts);
    const ms = performance.now() - started;
    const files = packageFiles(recipe, parts, templates);
    answer = { urdf, files, ms };
    if (zipped) answer.zip = Buffer.from(await (await zip("robot", files)).arrayBuffer()).toString("base64");
  } catch (error) {
    answer = { error: `${error.name}: ${error.message}` };
  }
  console.log(JSON.stringify(answer));
}
