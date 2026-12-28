# Robot Description Setup Assistant

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/01-start-dark.png">
    <img src="docs/images/01-start-light.png" width="800" alt="The start screen of the web app: its logo and name, buttons to browse robots and to build an assembly, and four collaborative arms whose poses form the letters R, D, S and A, each traced with a green line">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/sshaizkhan/robot-description-setup-assistant/actions/workflows/ci.yml"><img src="https://github.com/sshaizkhan/robot-description-setup-assistant/actions/workflows/ci.yml/badge.svg?branch=master" alt="CI"></a>
  <a href="https://docs.ros.org/en/humble/"><img src="https://img.shields.io/badge/ROS_2-Humble-blue" alt="ROS 2 Humble"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-BSD--3--Clause-blue" alt="License: BSD-3-Clause"></a>
</p>

**Find an industrial robot, look at it in 3D in your browser, and download a ROS 2 package that starts it.** The catalog
holds 451 arms from KUKA, FANUC, ABB, Yaskawa Motoman and Universal Robots, 2 Robotiq grippers and 5 bases.

Normally you search for a URDF, build it and open RViz, just to see whether it is the right robot. Here you click on it.

## What it does

- **Browse.** Search the catalog, or filter it by type, brand, number of axes, payload and reach.
- **Look closely.** Turn the robot in 3D, move each joint with a slider, and show its collision meshes. *Randomize pose*
  looks for a pose in which the robot does not hit itself.
- **Combine.** Put an arm on a base and a gripper on its flange, and see how they fit.
- **Mirror a running robot.** Switch on **Live (ROS)**, and the 3D view follows `/joint_states`.
- **Export.** Download `<robot>_bringup`, a ROS 2 package with a launch file for `robot_state_publisher` and
  `joint_state_publisher_gui`.

![A KUKA arm in the 3D viewer, with one slider per joint and a button for a random pose](docs/images/05-viewer-3d.png)

| Catalog | Assembly builder |
|---|---|
| ![The catalog: filters on the left, and a grid of robots with pictures](docs/images/02-catalog-all.png) | ![The assembly builder: a list of parts on the left, an arm with a gripper on a pedestal, and its joint sliders](docs/images/06-assembly-builder.png) |

## Quick start

You need Ubuntu 22.04 with [ROS 2 Humble](https://docs.ros.org/en/humble/Installation.html), Python 3.10 with
`python3-venv` or [uv](https://docs.astral.sh/uv/), and `git`, `curl`, `tar` and `gzip`. Allow about 3 GB of disk space.
Node.js is optional: without `npm`, `run.sh` downloads its own copy into `.cache/`.

**1. Get the code.** The scripts expect the repository in the `src` folder of a colcon workspace.

```bash
mkdir -p ~/ros2_ws/src && cd ~/ros2_ws/src
git clone https://github.com/sshaizkhan/robot-description-setup-assistant.git
cd robot-description-setup-assistant
./bootstrap.sh
```

> [!IMPORTANT]
> Do not use `git clone --recurse-submodules`. The robot packages store their meshes gzip-compressed, and git can only
> unpack them after `bootstrap.sh` has registered the `daegz` filter (in your global git configuration). If you already
> cloned that way, run `./bootstrap.sh` to repair it.

**2. Install the dependencies and build**, once:

```bash
source /opt/ros/humble/setup.bash
rosdep install --ignore-src -y --skip-keys parallel_gripper_controller --from-paths \
  robot_* deps/{abb,fanuc,kuka,ur,yaskawa}_robot_descriptions deps/ros2_robotiq_gripper/robotiq_description
BUILD=1 ./bootstrap.sh
```

The skipped package drives a real Robotiq gripper and has no Humble release. The build runs one package at a time, so it
also works on a machine with little memory.

**3. Run it:**

```bash
./run.sh
```

Open <http://127.0.0.1:8000>. The first start takes longer: it sets up Python, builds the web page and downloads the
meshes for the browser.

| Command | Effect |
|---|---|
| `./run.sh 0.0.0.0 8000` | Also reachable from other machines. The app has no login, so use it only on a network you trust |
| `BUILD_FRONTEND=1 ./run.sh` | Builds the web page again, for example after an update |
| `SKIP_MESH_BUNDLE=1 ./run.sh` | Does not download the meshes for the browser. Large robots may not display |
| `ROS_SETUP=<file> ./run.sh` | Uses another ROS `setup.bash` than `/opt/ros/humble/setup.bash` |

<details>
<summary><b>Build by hand instead of <code>BUILD=1 ./bootstrap.sh</code></b></summary>

```bash
cd ~/ros2_ws
source /opt/ros/humble/setup.bash
colcon build --merge-install --symlink-install --parallel-workers 1 \
  --packages-select robot_catalog_msgs robot_catalog_core robot_catalog_server \
    robot_description_setup_assistant abb_robot_descriptions fanuc_robot_descriptions \
    kuka_robot_descriptions ur_description yaskawa_robot_descriptions robotiq_description
source install/setup.bash
```

`--symlink-install` avoids a second copy of the meshes. Do not build all packages in parallel on a machine with little
memory.

</details>

### Run it in Docker

Docker needs neither ROS 2 nor Ubuntu 22.04 on your machine. Any folder will do:

```bash
git clone https://github.com/sshaizkhan/robot-description-setup-assistant.git
cd robot-description-setup-assistant
scripts/docker-image.sh build
docker run --rm --init -p 127.0.0.1:8000:8000 rdsa
```

Open <http://127.0.0.1:8000>. To show the joint states of a robot on your network, replace the `-p` option with
`--network host` (Linux only).

### Use a downloaded package

Unzip it into the workspace that holds the robot packages, then build and launch it. For the KUKA KR 10 R1420:

```bash
cd ~/ros2_ws
unzip ~/Downloads/kr_10_r1420_bringup.zip -d src
colcon build --merge-install --symlink-install --packages-select kr_10_r1420_bringup
source install/setup.bash
ros2 launch kr_10_r1420_bringup view.launch.py
```

Move the sliders with **Live (ROS)** switched on, and the robot in the browser follows.

## The catalog

| Brand | Entries | Package |
|---|--:|---|
| KUKA | 156 | [kuka_robot_descriptions](https://github.com/sshaizkhan/kuka_robot_descriptions) |
| FANUC | 111 | [fanuc_robot_descriptions](https://github.com/sshaizkhan/fanuc_robot_descriptions) |
| ABB | 99 | [abb_robot_description](https://github.com/sshaizkhan/abb_robot_description) |
| Yaskawa Motoman | 76 | [yaskawa_robot_descriptions](https://github.com/sshaizkhan/yaskawa_robot_descriptions) |
| Universal Robots | 9 | [Universal_Robots_ROS2_Description](https://github.com/UniversalRobots/Universal_Robots_ROS2_Description) |
| Robotiq grippers | 2 | [ros2_robotiq_gripper](https://github.com/PickNikRobotics/ros2_robotiq_gripper) (2F-85, 2F-140) |
| Bases | 5 | This repository: floor plate, small and large pedestal, workbench mount, mobile base |

The four packages at the top also work on their own, without this app. Each README lists its models and their known
issues.

### Add an entry

The catalog is a folder of YAML files, [`config/catalog/`](robot_description_setup_assistant/config/catalog).

- **A gripper or base:** add a `.yml` file to `end_effectors/` or `bases/`. The
  [end-effector guide](robot_description_setup_assistant/config/catalog/end_effectors/README.md) explains the fields and
  how parts are attached to each other.
- **An arm of the four large brands:** add it to its package, update the submodule, and run
  `python3 scripts/generate_catalog.py`. The script overwrites `arms/<brand>.yml`, so do not edit those files by hand.

## How it works

```mermaid
flowchart LR
    Browser["<b>Browser</b><br/>React + three.js"]
    API["<b>Web server</b><br/>Python, FastAPI"]
    Node["<b>robot_catalog_server</b><br/>C++ ROS 2 node"]
    Files["Catalog (YAML)<br/>robot packages"]
    ROS["Robot driver, bag or<br/>downloaded package"]

    Browser <-- "HTTP, WebSocket" --> API
    API <-- "ROS services" --> Node
    Node --- Files
    ROS -- "/joint_states" --> API
```

`run.sh` starts two processes. A C++ node reads the catalog, runs `xacro`, finds the meshes and checks for missing
packages. A thin Python server passes its answers to the browser, which draws the robot. The app needs neither RViz nor
MoveIt.

**[ARCHITECTURE.md](ARCHITECTURE.md)** has the details: who parses the URDF, where joint states come from, and each step
from click to picture.

<details>
<summary><b>ROS services and HTTP addresses</b></summary>

| Service (`robot_catalog_msgs/srv/`) | Request → response |
|---|---|
| `catalog/get_robots` | `offset, limit` → `robots_json, total` |
| `catalog/get_categories` | → `categories_json` |
| `catalog/filter_robots` | type, category, payload, reach, joints, collaborative, tags, text, `offset, limit` → `robots_json, total` |
| `catalog/validate_robot` | `robot_id` → `found, ok, missing_packages[]` |
| `catalog/get_urdf` | `robot_id` → `found, ok, urdf_xml, missing_packages[], error` |
| `catalog/resolve_mesh` | `package, rel_path` → `ok, too_large, size_bytes, data[], media_type` |

| HTTP | Returns |
|---|---|
| `GET /api/robots`, `GET /api/robots/{id}` | All entries, or one |
| `POST /api/robots/filter` | The entries that match a filter |
| `GET /api/categories` | Brands and part types |
| `GET /api/robots/{id}/urdf` | The URDF, after `xacro` |
| `GET /api/robots/{id}/validate` | Missing ROS packages |
| `GET /api/robots/{id}/package` | The bringup package as a zip file |
| `GET /meshes/{package}/{path}` | A mesh of a robot package, up to 5 MiB (else HTTP 413) |
| `WS /ws/joint_states` | The latest `/joint_states`, about 10 times a second |

</details>

<details>
<summary><b>Meshes for the browser</b></summary>

The robot packages hold COLLADA meshes (`.dae`), which are slow to read in a browser. CI converts them once to
compressed glTF (`.glb`) and publishes them as a GitHub pre-release named `meshes-<hash>`. These bundles are not versions of
the software. The hash is made of the meshes and the converter, so a new bundle is only needed when one of them changes.

`run.sh` calls [`scripts/mesh-bundle.sh`](scripts/mesh-bundle.sh), which gets the bundle for your checkout:

- **It is published:** the script downloads it.
- **It is not published:** the script keeps the unchanged meshes of the newest bundle, and the viewer shows the `.dae`
  for the rest. `scripts/mesh-bundle.sh build` converts those.
- **You are offline and have no bundle:** the script converts all meshes itself, which is slow.

</details>

## Repository layout

| Path | Contents |
|---|---|
| `robot_catalog_core/` | C++ library: catalog, filter, URDF, meshes |
| `robot_catalog_msgs/` | Definitions of the ROS services |
| `robot_catalog_server/` | C++ node that offers the services |
| `robot_description_setup_assistant/` | Catalog, images, bases and a launch file, no code |
| `deps/` | Submodules: the [web app](https://github.com/sshaizkhan/app-robot-description-setup-assistant) and the robot packages |
| `scripts/` | Catalog generator, mesh bundle and checks for CI |
| `bootstrap.sh`, `run.sh` | Set up, and start the app |

## Limitations

- **An assembly is a preview.** The download holds one catalog entry, not the combination of arm, gripper and base.
- **Only the Universal Robots arms have full data.** The other 442 arms have no payload or reach in the catalog,
  so the filters for payload, reach and collaborative robots do not work for them.
- **5 delta robots do not work in ROS** (3 ABB IRB 360 and 2 FANUC M-1iA). Their arms form closed loops, which a URDF
  cannot describe.
- **Some models have known inaccuracies**, for example at the flange of palletizers. Read the README of the robot package
  before you use a model on a real robot.
- **The models of the four large brands have no inertial data.** They suit visualization and kinematics, not dynamics
  simulation.
- **Tested on ROS 2 Humble only.**

## Contributing

[CI](.github/workflows/ci.yml) builds the workspace, runs the tests, starts the app, checks every catalog entry and uses
the app in a browser. The
[web app](https://github.com/sshaizkhan/app-robot-description-setup-assistant#test) has its own tests, and a
[guide](https://github.com/sshaizkhan/app-robot-description-setup-assistant/blob/master/QUICKSTART.md) for working on it
with hot reload. A [dev container](.devcontainer) for VS Code is included.

<details>
<summary><b>Scripts</b></summary>

| Script | Purpose |
|---|---|
| [`bootstrap.sh`](bootstrap.sh) | Registers the mesh filter and gets the submodules without their history. `BUILD=1` also builds |
| [`scripts/mesh-bundle.sh`](scripts/mesh-bundle.sh) | Manages the meshes for the browser: `hash`, `fetch`, `download`, `build`, `reuse`, `pack` |
| [`scripts/generate_catalog.py`](scripts/generate_catalog.py) | Writes `arms/<brand>.yml` from the robot packages. `--check` only validates |
| [`scripts/make_placeholder.py`](scripts/make_placeholder.py) | Draws the grey card image for robots without a picture |
| [`scripts/render_images.py`](scripts/render_images.py) | Draws the catalog pictures with the 3D viewer of a running app |
| [`scripts/smoke_test.py`](scripts/smoke_test.py) | Checks every catalog entry of a running app: URDF, meshes and download |
| [`scripts/browser_check.py`](scripts/browser_check.py) | Uses a running app in a real browser |
| [`scripts/test_packages.sh`](scripts/test_packages.sh) | Downloads packages from a running app, builds and launches them |
| [`scripts/check-submodules.sh`](scripts/check-submodules.sh) | Checks that every submodule commit is on a branch or tag |

</details>

<details>
<summary><b>Publish a release</b></summary>

Set the same version in every `robot_*/package.xml` on `master`, and wait for CI on `master`. Then push the matching tag,
such as `v0.2.0`. [`release.yml`](.github/workflows/release.yml) does the rest.

</details>

## License

Released under the [BSD 3-Clause License](LICENSE).

The submodules keep their own terms. The KUKA package is under the Apache License 2.0. The meshes of the UR20 and UR30
are under Universal Robots' terms for graphical documentation, see the
[license section](https://github.com/UniversalRobots/Universal_Robots_ROS2_Description#license) of their package. Product
names are trademarks of their owners. This project is not affiliated with or endorsed by any robot manufacturer.
