# Changelog

All notable changes to this project are listed here. The versions follow [Semantic Versioning](https://semver.org).
`rdsa/package.xml`, `rdsa_parts/package.xml` and `frontend/package.json` always carry the same version.

## [1.1.0] - 2026-12-31

### What works differently from 1.0.0

- The project moved to the `tinfoilmoon` organization. The website is now
  <https://tinfoilmoon.github.io/robot-description-setup-assistant/>, the old address answers 404, and the Docker
  image is `ghcr.io/tinfoilmoon/robot-description-setup-assistant`. Clones of the old address keep working through
  GitHub's redirect.
- A reload of the page comes back to the same view, assembly, turns, offsets and pose. A new tab still opens on the
  start screen.
- The address names the page, the robot, the filters or the assembly, so Back and Forward move between them.
- The start screen robots read R, D, S, A from left to right, as in the README.
- Your own STL and OBJ parts need a unit: the part form no longer assumes millimetres. A COLLADA file keeps its own.
- The downloaded package has `config/pose.yaml` with the pose you left the joints in, a starter SRDF when it holds an
  arm, and `assembly.json`. Its launch file starts in that pose.
- In the app on your computer, a turned assembly gets the full package (xacro, prefix, `dependencies.repos`), not only a
  joined URDF.
- `rdsa-mcp` discloses less by default: paths in replies are relative to `<input>` and `<output>`, and file text,
  renders, logs and artifact bodies are withheld. It refuses network access unless started with `--allow-network`, and
  only start flags can widen what it releases. `--release path=release --release source_text=release` gives the old
  replies. See `docs/privacy.md`.
- Building the frontend needs Node 24.

### App and website

- Sort the catalog by payload or reach, with the brands grouped by kind. The Builder has the same brand filter and sort.
- Copy link shares a robot, the filters or an assembly with its turns and offsets. Your own parts stay out of links.
- Mounting offsets: move a part off the flange below it in x, y and z, and tilt it in roll and pitch.
- Each joint slider shows its limits and has a number field in degrees or mm. Copy pose gives the pose as YAML.
- Download URDF and Copy URDF, and in the app on your computer the URDF with its meshes.
- A tool point for each catalog gripper, a vacuum cup and an adapter plate in the parts, and a form to ask for a robot.
- The start screen shows three first steps and links to `docs/next-steps.md` for MoveIt 2 and
  simulation. Each robot links to a bug report about its model, and under the 3D view each model names its source
  package, commit and license.
- Robot Designer (`#/designer`): author an arm, gripper or fixture from links, joints and frames, with undo, a
  diagnostic for each missing value and the source of each number. It runs in the browser.
- Robot Doctor page: diagnose a URDF or a description package someone gave you. It needs the app on your computer; the
  website says so.
- A pick-and-place task panel in the catalog screens the arms against a task's payload and reach, and a pose study
  checks candidate robots and pedestals with IK, collision and singularity checks.
- Fixes: parts with `&` or `<` in link names, materials of the same name in two parts, COLLADA units in snapping,
  `file://` meshes in packages, refusals that show the app's reason, and a model that comes into sight on a phone.

### For agents and engineers

- `rdsa-mcp`, an MCP server over stdio for Claude Code, Codex and other clients: search and describe parts, resolve
  assemblies, check payload, inspect packages read-only, export ROS 2, URDF, MuJoCo and OpenUSD models, verify the
  exact bytes, render previews, import your own parts and repair descriptions. Install it with pip or use it in the
  Docker image. See `docs/mcp.md`.
- `rdsa-doctor` and the MCP tool `diagnose_description` say what fails in a description, where, and what to do next.
- `python3 -m rdsa.changes` compares two revisions of a robot and plans which checks to run again.
- RobotDefinition v1, an editable model of one authored component, with kinematic chains from joints or DH tables,
  gripper authoring, geometry import with explicit units, persistent projects with revision checks, recorded poses
  from CSV and ROS bags, and an engineering handover bundle. See `docs/authoring.md`.

### Running it

- ROS 2 Jazzy, and Humble until its end of life in May 2027.
- Docker image: `docker run --rm --init -p 127.0.0.1:8000:8000 ghcr.io/tinfoilmoon/robot-description-setup-assistant:1.1.0`.

## [1.0.0] - 2026-12-29

The first release.

### Catalog

- 206 arms from ABB, FANUC, KUKA, Universal Robots and Yaskawa Motoman, 2 Robotiq grippers and 5 bases.
- Only openly licensed or manufacturer-published robot models. FANUC, Yaskawa and most KUKA arms come from the
  packages the manufacturers publish. The start screen links to the licenses of the robot models.
- Each part has a picture, a proper name, and its payload and reach where known.

### App

- Search the catalog, or filter it by type, brand, number of axes, payload and reach.
- Put an arm, a gripper and a base together into one robot.
- Turn the robot in 3D, move each joint with a slider, pick a random pose, and show the collision shapes.
- A warning when the gripper alone is too heavy for the arm.
- Live view: shows the joint states of a running robot. The topic and joint prefix can be chosen.
- Download the assembly as a ROS 2 package that builds in an empty workspace. `view.launch.py` opens it in RViz.
- Add your own parts in the Assembly Builder: a gripper or a base from one STL, DAE or OBJ file, an arm from its URDF and
  meshes. They stay in the browser, work on the website too, and go into the downloaded package.
- Your parts snap into place: the mounted side faces the flange or the floor, centred, and an arm's flange is the end face
  of its last link. The snap fills in fields that stay editable.
- Frames in the 3D view show x, y and z at each flange and mount, and Mounting turns a part about the flange below it.
- The start screen shows the version in its bottom left corner, linked to the source code on GitHub.
- On the start screen, the robots bend into the letters R, D, S and A.
- A website version without a server, which always shows the latest release:
  <https://sshaizkhan.github.io/robot-description-setup-assistant/>.

### Running it

- ROS 2 Jazzy, and Humble until its end of life in May 2027.
- `./run.sh` downloads the prebuilt mesh bundle and starts the app.
- Docker image: `docker run --rm --init -p 127.0.0.1:8000:8000 ghcr.io/sshaizkhan/robot-description-setup-assistant:1.0.0`.

[1.1.0]: https://github.com/tinfoilmoon/robot-description-setup-assistant/releases/tag/v1.1.0
[1.0.0]: https://github.com/sshaizkhan/robot-description-setup-assistant/releases/tag/v1.0.0
