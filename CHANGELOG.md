# Changelog

All notable changes to this project are listed here. The versions follow [Semantic Versioning](https://semver.org).
`rdsa/package.xml`, `rdsa_parts/package.xml` and `frontend/package.json` always carry the same version.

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

[1.0.0]: https://github.com/sshaizkhan/robot-description-setup-assistant/releases/tag/v1.0.0
