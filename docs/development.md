# Development

Set up the workspace as described in the [quick start](../README.md#quick-start) first.

## Work on the web page

Start the app with `./run.sh`, and in a second terminal:

```bash
cd frontend
npm ci
npm run dev
```

Open the address that Vite prints. The page there changes as you save a file. It gets its data from the app on port 8000.
Without `npm run dev`, `run.sh` builds the page again when a file in `frontend/` has changed.

## Work on the Python code

`rdsa/` needs no `colcon build`: `run.sh` starts it from the source folder. Restart it to see a change. Robots, pictures
and `catalog.yaml` come from the workspace. With `--symlink-install`, which `bootstrap.sh` uses, only new files need
another build.

## Test

| Command | What it checks |
|---|---|
| `cd frontend && npm run lint && npm test` | The web page |
| `cd rdsa && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m pytest` | The Python packages, with small fake robots. Needs a sourced ROS 2 |
| `python3 -m pytest tests` | `bootstrap.sh` and the tools. Those for the meshes are skipped without the packages in `tools/mesh-tools.txt` |
| `npm run test:coverage` (in `frontend`), `pytest --cov=rdsa` (in `rdsa`) | How much of the code the tests run. CI fails below 77 % of the statements of the web page and 90 % of `rdsa` |
| `tools/robot_check/check.sh vendor/abb_robot_descriptions` | Every robot of a package. Needs the sourced workspace |

These use a running app:

| Command | What it checks |
|---|---|
| `python3 tests/smoke_test.py http://127.0.0.1:8000` | Every catalog entry, and an arm of every brand with every gripper and base |
| `tests/test_packages.sh http://127.0.0.1:8000 ur3+robotiq_2f85` | Downloads packages, builds them and opens them in RViz. Needs Xvfb and ImageMagick |
| `tests/test_clean_workspace.sh PACKAGE.zip` | Builds and checks each downloaded package alone, in a workspace and a process of its own with only the ROS base sourced: pins, build, frames, poses, meshes. Writes a report per package with `REPORTS=folder`. Needs a ROS 2 without our packages |
| `python3 tests/browser_check.py http://127.0.0.1:8000` | Uses the app in a browser. With `--hosted`, the [website without a server](architecture.md#the-website-without-a-server) |

The browser check needs the same versions as CI, in an environment of its own:

```bash
python3 -m venv .cache/browser
.cache/browser/bin/pip install -r tests/requirements-browser.txt
.cache/browser/bin/playwright install --with-deps chromium
.cache/browser/bin/python tests/browser_check.py http://127.0.0.1:8000
```

On Humble, whose Python 3.10 is too old for Pillow 13, install with `sed 's/^pillow==.*/pillow<13/' tests/requirements-browser.txt > /tmp/browser.txt` and `-r /tmp/browser.txt`, as CI does.

CI runs all of them on Jazzy, and once a week on Humble. A [dev container](../.devcontainer) for VS Code is included.

### Acceptance checks of exported packages

[docs/acceptance.md](acceptance.md) lists the whole release gate of #266. [`tests/acceptance/`](../tests/acceptance) has the
checks of #246, #247 and #266 on exported packages, which CI runs on Jazzy in the job
`clean-workspace`. With the description packages sourced and `rdsa/` on the Python path:

```bash
python3 tests/acceptance/export_packages.py /tmp/exports      # the packages and the URDF bundle
python3 tests/acceptance/ros_acceptance.py /tmp/exports /tmp/reports   # in a ROS without our packages
python3 tests/acceptance/check_bundle.py /tmp/exports/bundle/ur10e_robotiq_2f85_pedestal_large \
  --expect tests/acceptance/ur10e_robotiq_2f85_pedestal_large.json  # anywhere, without ROS
```

`export_packages.py` gets the arm, the assembly and the bundle from `rdsa-mcp`, through a real MCP client over stdio
(`resolve_assembly`, `export_model`, `verify_artifact`), so every later check runs on what an agent receives. It also
needs the `mcp` package of `rdsa/requirements-mcp.txt`. It stops if a ROS 2 package from `export_model` differs in any
byte from the one the app downloads. `exports.json` keeps every call and answer. The bundle copies licenses only where
it finds them beside the installed meshes. A workspace built with `--symlink-install`, as `bootstrap.sh` builds it, has
them. A plain `colcon build` does not install them, so the bundle reports `ASSET_NOT_REDISTRIBUTABLE`.

The expected poses of `ur10e_robotiq_2f85_pedestal_large.json` come from `expectations.py`, which works them out from
the Denavit-Hartenberg table of Universal Robots and never reads a URDF. `ros_acceptance.py` checks that a package
without the pin of a repository fails whatever was built before it, and that a reversed turn fails on its poses even
though every frame name is there.

The runner itself is [`rdsa/rdsa/verify/clean_workspace.py`](../rdsa/rdsa/verify/clean_workspace.py), with
`check_package.py` beside it; both need only the Python of ROS. The target `ros2_description` uses them as its
verifier at the levels `generated` (files only, no ROS), `build` and `runtime`; without ROS 2, vcstool, colcon or rosdep
the checks of the last two are `not_run`, never `pass`. The targets `urdf`, `urdf_bundle` and `xacro` write the URDF
with its references, the URDF with its meshes beside it, and the editable xacro. `urdf_bundle` is verified at the
levels `static` and `pybullet`, which loads the same bundle in PyBullet (docs/simulators.md).

A change of only text and pictures, such as `docs/`, `README.md` or the issue forms, skips the build: the list of such
paths is in [`tools/ci_changes.py`](../tools/ci_changes.py). On `master` it skips only when CI passed on the commit
before. License files always build, because the mesh bundle carries them. Lint and the check of the pull request
description always run.

`ci.yml` also runs for GitHub's merge queue (the `merge_group` event), and there it always builds. The queue merges a
group of pull requests only once the checks that `master` requires passed on all of them together, so any check that
is made required must also run on `merge_group`: a check that never reports keeps the queue waiting. Mesh bundles and
releases still come only from a push to `master`.

The organization gets 20 runners at a time, so jobs wait for each other. In the queue only `lint`, `changes` and
`build-and-test` run: the other jobs (`docker`, `mcp-install`, `clean-workspace`, `simulator-models`, `gazebo-models`) gate nothing
there, and they run on the pull request and again on the push to `master`. A job that becomes required must run on
`merge_group` again, because GitHub counts a skipped job as passed. `lint` and `mcp-install` do not depend on the ROS
version, so the Humble run (`humble.yml`, and the Humble half of `weekly.yml` and `release.yml`) leaves them to Jazzy.

The queue makes `master` the very commit it tested. So on a push to `master`, `build-and-test` (Jazzy) does not run
again when a `merge_group` run of that same commit passed it and still has its packages: `changes` finds that run,
and `clean-workspace`, `simulator-models`, `gazebo-models` and `publish-meshes` take its packages and new meshes from there. A push
that did not come through the queue, a queue run that failed, or one whose artifacts expired builds as before. Every
other job, Humble included, runs on `master` as it did, so Release and the website still start only from a CI run
that passed completely.

## Tools

| File | Purpose |
|---|---|
| [`tools/mesh-bundle.sh`](../tools/mesh-bundle.sh) | Manages the meshes for the browser: `hash`, `fetch`, `download`, `build`, `reuse`, `pack` |
| [`tools/optimize_meshes.py`](../tools/optimize_meshes.py) | Converts one package to `.glb` files. The script above calls it |
| [`tools/used_meshes.py`](../tools/used_meshes.py) | Writes the list of the meshes that the catalog uses. Only those are converted |
| [`tools/mesh_slim.py`](../tools/mesh_slim.py) | Simplifies the meshes of a robot package, before you commit them |
| [`tools/render_images.py`](../tools/render_images.py) | Draws the catalog pictures with the 3D viewer of a running app |
| [`frontend/start-animation/`](../frontend/start-animation) | Draws the start screen animation: robots, poses and timing are in `timeline.ts`, how to run it is in `render.py`. `readme_gif.py` makes the README pictures from it |
| [`tools/check-submodules.sh`](../tools/check-submodules.sh) | Checks that every submodule commit is on a branch or tag |
| [`tools/set-repo-owner.sh`](../tools/set-repo-owner.sh) | Points every link to this repository and its website at a new GitHub owner, such as after a rename of the organization: `tools/set-repo-owner.sh <owner>`. `tests/test_repo_owner.py` fails while a link names another owner |
| [`tools/robot_check/`](../tools/robot_check) | The check of the robot packages |
| [`docker/image.sh`](../docker/image.sh) | Builds and tests the Docker image |

## Update the robot packages

Once a month Dependabot opens a pull request for every submodule that has new commits. CI builds it with all robots and
converts the meshes that changed. A robot that is new there also needs an entry in
[`rdsa_parts/catalog.yaml`](../rdsa_parts/catalog.yaml) and a picture in `rdsa_parts/images/`.

If the catalog then uses other meshes, CI fails and says that `used-meshes.txt` is out of date. Build the workspace,
source it, run `rdsa/.venv/bin/python tools/used_meshes.py` and commit the file. Read the license of the new meshes first:
they are published in the mesh bundle.

`vendor/kuka_robot_descriptions` holds only what `vendor/kroshu_kuka_robot_descriptions`, the repository of KUKA, does not
have, or has with a flaw. Remove a robot from the first one when the second has it right.

## Change the check of the robot packages

The packages name a commit of this repository in their `.github/workflows/ci.yml`, so a change here cannot break them
by surprise. To give them a new version, put the new commit there.

## Publish a release

Set the same version in `rdsa/package.xml`, `rdsa_parts/package.xml` and `frontend/package.json`, which the start
screen shows. Run `npm version --no-git-tag-version <version>` in `frontend/` to set its lock file too. Add a section
for the version at the top of [`CHANGELOG.md`](../CHANGELOG.md), and merge that to `master`. Nothing else is needed.

Once CI passes on `master`, which publishes the mesh bundle if it is new, [`release.yml`](../.github/workflows/release.yml)
sees a version without a release. It checks the versions and the changelog, publishes the Docker image
`ghcr.io/sshaizkhan/robot-description-setup-assistant`, makes the tag such as `v1.1.0` and the GitHub release, with the
changelog section as its notes, and starts [`website.yml`](../.github/workflows/website.yml), which publishes that
release on GitHub Pages. A merge that keeps the version releases nothing. Pushing a tag by hand works too.
