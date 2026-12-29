# 1. Join the parts of the website's models in the browser

| | |
|---|---|
| Status | Proposed. The website still uses the generator of today |
| Issue | [105](https://github.com/sshaizkhan/robot-description-setup-assistant/issues/105) |
| Prototype | [`prototypes/composition/`](../../prototypes/composition) |

## The question

The website has no server, so [`rdsa.hosted`](../../rdsa/rdsa/hosted/__init__.py) writes every arm with every gripper and base
ahead: `A × (G + 1) × (B + 1) + G + B` URDF files, and as many packages. With 204 arms, 2 grippers and 5 bases these are 3679
models. A third gripper adds 1225 models. An offset between two parts, such as an arm 10 cm from the middle of its table, has no
end of values, so it cannot be written ahead at all.

## Options

| | A. Every model ahead (today) | B. Join parts in the browser | C. Both: common models ahead, the rest joined |
|---|---|---|---|
| Files grow with | Arms × grippers × bases | Arms + grippers + bases | Arms + grippers + bases, plus the common ones |
| Offsets | Impossible | Any | Any, but only on the joined path |
| `xacro` runs | On our side, for each model | On our side, once per part | On our side, both |
| Code that joins parts | Python | Python and JavaScript | Python and JavaScript |
| What can go wrong | The site gets too large | The two differ | The two differ, and only for some models |

## Decision

**B.** Each part is expanded by `xacro` once, with open places for its prefix, parent and origin. The browser fills these places
in and puts the parts together. It never evaluates xacro, so macros of any maker work as before.

C was dropped, because it saves nothing: a joined model is joined in at most 3 ms on this machine and shows as fast as a finished file.

**A stays as the fallback and as the reference.** The generator is not removed. CI writes a few models with it and compares.

## The recipe

The recipe says what to join. The app on a computer and the website use the same one:

```json
{
  "version": 1,
  "prefix": "",
  "parts": [
    {"id": "table_mount", "revision": "…", "parent": null, "xyz": [0, 0, 0], "rpy": [0, 0, 0]},
    {"id": "ur3", "revision": "…", "parent": {"part": "table_mount", "frame": "mount_point"},
     "xyz": [-0.18, 0.15, 0], "rpy": [0, 0, -0.6]}
  ]
}
```

- **Parts** have the ids of the catalog. `revision` is a hash of the expanded part, its packages and commits.
- **Frames** are link names without the prefix. `null` is the link `world`. A parent comes before the parts on it.
- **Offsets** are in metres and radians (roll, pitch, yaw, as in URDF). They start at the parent frame, after the `flange_rpy` of
  the catalog.
- **An offset gets a link of its own,** `<prefix><id>_mount_link`, and the macro gets a zero origin. The macro of the Robotiq
  2F-140 applies its origin only after a turn of 90°, so an offset given to it would point another way.
- **The prefix** has only letters, digits and `_`. It goes before every link and joint except `world`.
- **Meshes** are `package://` addresses in the part. All were checked when the part was written.

| | On a computer | On the website |
|---|---|---|
| Recipe to model | `assembly` writes a xacro file, `xacro` expands it | `compose.js` fills in the expanded parts |
| Recipe to package | `export` | `compose.js`, with the texts of `export` |
| Refused | Not a tree, missing mesh, changed revision | Unknown version, part, frame or revision, same name twice |

A part is one tree with all its meshes when it is written. So a joined model can only fail if a frame does not exist or if two
parts use the same name, and the browser checks both.

**A macro that does not fit** (no `parent` or `origin` parameter) needs `root` in the catalog, as for the Yaskawa arms. If the
names of a part depend on its prefix or parent in another way, the comparison below finds it, and that part stays out of the site.

**Old links:** a link holds a recipe. If a part has another revision by now, the page says so, as it does today when files change
(#101), and offers the new model. An unknown `version` is refused and never guessed.

## What was measured

Robot packages of commit `00e8b3d` (211 parts without the UR20 and UR30, whose license does not allow every website), 4 cores of an Intel
Xeon at 2.1 GHz, 16 GB, `xacro` 2.1.1, Chromium of Playwright 1.66.1.

| Whole catalog | A, today | B, prototype |
|---|--:|--:|
| Model files | 7358 | 212 |
| Their size | 90.5 MB | 2.0 MB |
| All files of the site | 10398 | 3252 |
| Size of the site | 228 MB | 140 MB |
| Time to write the site | 111 s | 25 s |

About 19 s of both times go to the license check, which expands every part once more, one after another.

In the browser, median of 5 runs with an empty cache at 10 Mbit/s and 40 ms delay. The preview counts from the click on the arm
until all meshes show, and includes the code of the 3D view:

| Model | Preview A | Preview B | Download A | Download B | Model data A | Model data B |
|---|--:|--:|--:|--:|--:|--:|
| `ur3` | 2.36 s | 2.48 s | 46 ms | 105 ms | 12 kB | 14 kB |
| `crx10ia_l` | 2.43 s | 2.41 s | 44 ms | 102 ms | 8 kB | 10 kB |
| `ur3` + `robotiq_2f85` + `pedestal_small` | 2.64 s | 2.59 s | 45 ms | 103 ms | 22 kB | 29 kB |

The first download of B also fetches the texts of the package, which explains the difference.

**Projected, not measured,** from 24.6 kB and 25 ms per model of A, and 9.5 kB per part of B:

| Arms, grippers, bases | Models | A, model files | A, time | B, model files |
|---|--:|--:|--:|--:|
| 300, 10, 10 | 36,320 | 0.9 GB | 15 minutes | 3 MB |
| 500, 20, 15 | 168,035 | 4.1 GB | 70 minutes | 5 MB |

GitHub Pages allows 1 GB for a site.

## How the models compare

`compare.py` found no difference in:

- **All 3679 models of the website:** the URDF is the same XML, apart from comments and white space. This covers links, joints,
  limits, mimic joints and `package://` addresses. All package files are the same bytes, except the `assembly.json`, which is a
  recipe here, and the comments in the URDF.
- **80 models with random offsets, half of them with a prefix:** the same XML for each part, and every link within 1e-9 of where
  `xacro` puts it. Among them are the `ur3` with gripper and pedestal, and the `crx10ia_l`.
- **The xacro file in 80 composed packages:** `xacro` makes the composed URDF of it.

Six broken recipes are refused. The license page, the meshes and the pictures are the same files on both sites. Preview and
download ran in a folder of the host, without a server program, and asked for nothing outside of it.

## What is missing

- **`assembly.json` differs.** The two forms must become one, which is version 2 of the file that #102 introduced.
- **The `revision` differs.** #101 uses a hash of the whole URDF, the recipe has one for each part.
- **No fields for offsets.** The prototype takes them from the address, for example `?mount=ur3:-0.18,0.15,0:0,0,-0.6`.
- **The app on a computer knows no offsets.** `assembly` sets them to zero.
- **`CompressionStream` is needed** for the zip file. Browsers have it since 2023.
- **Found on the way:** today the 2F-140 points sideways on the Yaskawa GP165R, the only arm with a `flange_rpy`, for the reason
  given above. The composed model repeats this to stay comparable. It needs an issue of its own. A mount link solves it.

## Steps

Each is one pull request, and the website works after each.

1. **Recipe in Python.** `assembly` takes offsets and writes mount links. `assembly.json` becomes the recipe.
2. **Parts next to models.** `rdsa.hosted` also writes `data/parts/`, with the licenses of #98 and the mesh check of #99.
   `compose.js` moves to `frontend/src` in TypeScript.
3. **Compare in CI,** for a few models of each brand in every pull request, and for all of them each week.
4. **Switch the website over.** The page composes. The generator keeps an option to write all models.
5. **Fields for offsets** in the Assembly Builder, and links that hold a recipe.
6. **Stop writing all models,** when the weekly comparison has found nothing for a month.

Going back is a build with the generator of today, until step 6 and also after it.

## What would change this decision

- Parts whose expanded text depends on the part below in more than its name. Then text with open places is not enough.
- More than a few parts that the comparison refuses.
- A website with a server, which could run `xacro` itself.

## Run it again

In a sourced workspace, from the top of the repository. The browser needs `tests/requirements-browser.txt`:

```bash
export RDSA_SOURCES=$PWD/docker/sources.json PYTHONPATH=$PWD/rdsa:$PYTHONPATH
python3 -m rdsa.sources vendor rdsa_parts > docker/sources.json
(cd frontend && npm run build:hosted)
(cd frontend && npx vite build --mode hosted --configLoader native --config ../prototypes/composition/vite.config.mjs)
time python3 -m rdsa.hosted /tmp/a --page frontend/dist-hosted --meshes meshes-opt
time python3 prototypes/composition/parts.py /tmp/b --page prototypes/composition/dist --meshes meshes-opt
python3 prototypes/composition/compare.py /tmp/a /tmp/b
python3 prototypes/composition/measure.py /tmp/a /tmp/b
```
