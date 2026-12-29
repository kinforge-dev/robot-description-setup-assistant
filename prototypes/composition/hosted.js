/**
 * Takes the place of frontend/src/hosted.ts. The rest of the page is the same.
 *
 * "?mount=ur3:0.1,0,0.2:0,0,1.57" moves a part, because the page has no fields for it yet.
 */
import { composeUrdf, defaultRecipe, packageFiles, zip } from "./compose.js";
import { BASE } from "../../frontend/src/site.ts";

export { CATEGORIES_URL, findRobots, imageUrl, matches } from "../../frontend/src/hosted.ts";

const loaded = new Map();
function load(path, fetchImpl = fetch) {
  if (!loaded.has(path)) {
    const answer = fetchImpl(`${BASE}data/${path}.json`).then((resp) => {
      if (!resp.ok) throw new Error(`fetch ${path} failed: ${resp.status}`);
      return resp.json();
    });
    answer.catch(() => loaded.delete(path)); // to try again
    loaded.set(path, answer);
  }
  return loaded.get(path);
}

const offsets = Object.fromEntries(
  new URLSearchParams(location.search).getAll("mount").map((text) => {
    const [id, ...numbers] = text.split(":");
    const [xyz, rpy] = numbers.map((three) => three.split(",").map(Number));
    return [id, { xyz, rpy: rpy ?? [0, 0, 0] }];
  }),
);

async function recipeOf(ids, fetchImpl) {
  const wanted = [ids.arm, ids.end_effector, ids.base].filter(Boolean);
  const list = await Promise.all(wanted.map((id) => load(`parts/${id}`, fetchImpl)));
  return [defaultRecipe(list, offsets), Object.fromEntries(list.map((part) => [part.id, part]))];
}

export async function fetchUrdf(ids, fetchImpl = fetch) {
  return { urdf_xml: composeUrdf(...(await recipeOf(ids, fetchImpl))), mesh_base: `${BASE}meshes` };
}

const addresses = new Map();
export function packageUrl(ids) {
  const name = [ids.arm, ids.end_effector, ids.base].filter(Boolean).join("_");
  const url = `${BASE}data/models/${name}_bringup.zip`;
  addresses.set(url, ids);
  return url;
}

// There is no file at that address, so make it when somebody wants it.
document.addEventListener("click", async (event) => {
  const url = event.target.closest?.("a[download]")?.getAttribute("href");
  if (!addresses.has(url)) return;
  event.preventDefault();
  const [recipe, parts] = await recipeOf(addresses.get(url));
  const file = await zip(url.split("/").pop().replace(".zip", ""),
    packageFiles(recipe, parts, await load("templates")));
  const link = document.createElement("a");
  link.href = URL.createObjectURL(file);
  link.download = url.split("/").pop();
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
});
