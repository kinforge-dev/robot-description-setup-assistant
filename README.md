# Robot Description Setup Assistant

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/01-start-dark.gif">
    <img src="docs/images/01-start-light.gif" width="800" alt="The start screen of the web app: its logo and name, buttons to browse robots and to build an assembly, and four collaborative arms that bend into the letters R, D, S and A">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/tinfoilmoon/robot-description-setup-assistant/actions/workflows/ci.yml"><img src="https://github.com/tinfoilmoon/robot-description-setup-assistant/actions/workflows/ci.yml/badge.svg?branch=master" alt="CI"></a>
  <a href="https://docs.ros.org/en/jazzy/"><img src="https://img.shields.io/badge/ROS_2-Jazzy_%7C_Humble-blue" alt="ROS 2 Jazzy and Humble"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-BSD--3--Clause-blue" alt="License: BSD-3-Clause"></a>
</p>

**Find an industrial robot, look at it in 3D in your browser, and download a ROS 2 package that starts it.** The catalog
holds 206 arms from KUKA, FANUC, ABB, Yaskawa Motoman and Universal Robots, 2 Robotiq grippers, 2 simple tools and 5 bases. The
[website](https://tinfoilmoon.github.io/robot-description-setup-assistant/) has 204 of the arms: the license of the UR20
and UR30 meshes does not allow it, so they are only in the app on your computer.

Normally you search for a URDF, build it and open RViz, just to see whether it is the right robot. Here you click on it.

**[Try it in your browser](https://tinfoilmoon.github.io/robot-description-setup-assistant/)**, with nothing to install.
Install it on your computer, as below, for **Live** and the UR20 and UR30. After the download,
[docs/next-steps.md](docs/next-steps.md) shows how to go on to MoveIt 2 and simulation.

## What it does

- **Browse.** Search the catalog, filter it by type, brand, number of axes, payload and reach, and sort it by payload or reach.
- **Look closely.** Turn the robot in 3D, move each joint with a slider, and show its collision shapes over the picture.
  *Randomize pose* gives a random pose for a look at the robot.
- **Combine.** Put an arm on a base and a gripper on its flange. The result is one robot model, with one URDF.
- **Bring your own parts.** Add a gripper or a base from one STL, DAE or OBJ file, or an arm from its URDF and meshes, and
  combine them with the catalog. The files stay in your browser. See [docs/custom-parts.md](docs/custom-parts.md).
- **Design your own.** In **Robot Designer**, author a robot, gripper or fixture from its links, joints and frames, with
  undo, a diagnostic for every missing value and its source for every number. It runs in your browser. See
  [docs/designer.md](docs/designer.md).
- **Share it.** The address names the robot or the assembly with its turns, so **Copy link** shows a colleague the
  same thing, and Back and Forward work. Your own parts stay in your browser and are not in a link.
- **Mirror a running robot.** Switch on **Live (ROS)**, and the 3D view follows `/joint_states`, or the topic and joint prefix you choose.
- **Export.** Download the robot or the whole assembly as a ROS 2 package. Its launch file opens the robot in RViz, with
  one slider per joint, which start in the pose you left the joints in. It holds the same model that the 3D view shows.
  For tools without ROS, download or copy the URDF alone, or, in the app on your computer, the URDF with its meshes.
- **Let an agent do it.** `rdsa-mcp` gives Claude Code, Codex and other MCP clients the catalog, assembly checks,
  inspection and export as tools, on your computer over stdio. See [docs/mcp.md](docs/mcp.md).
- **Diagnose a description someone gave you.** Robot Doctor (`rdsa-doctor`, the MCP tool `diagnose_description` and
  the Robot Doctor page of the local app) reads a URDF or package without running it and says what fails, where, what
  probably causes what and what to do next. See [docs/doctor.md](docs/doctor.md).
- **Review a change.** `python3 -m rdsa.changes before.urdf after.urdf` says what changed in the mechanics of a robot
  (joints, axes, masses, collision meshes) and how far its tool moves at the poses you name. See
  [docs/model-diff.md](docs/model-diff.md).
- **Check robots in your CI.** `rdsa-ci` and a reusable GitHub workflow fail a pull request that breaks a robot model
  or moves it from its reviewed baseline, without running anything of the contribution. See [docs/ci.md](docs/ci.md).
- **See what your reports support.** `rdsa-readiness` (and the MCP tool `readiness_matrix`) projects stored
  verification, Doctor, physics and runtime reports into a matrix per target: geometry, kinematics, dynamics, runtime,
  paired runtimes and gripper motion, each with its evidence and whether it is still current. See
  [docs/readiness.md](docs/readiness.md).
- **Look up what a finding means.** `rdsa-guide` and the MCP tools `search_guidance` and `get_guidance` explain
  each diagnostic code, what each target keeps, and reviewed example calls, offline. See [docs/guidance.md](docs/guidance.md).

![A KUKA arm in the 3D viewer, with one slider per joint and a button for a random pose](docs/images/05-viewer-3d.png)

| Catalog | Assembly builder |
|---|---|
| ![The catalog: filters on the left, and a grid of robots with pictures](docs/images/02-catalog-all.png) | ![The assembly builder: a list of parts on the left, an arm with a gripper on a pedestal, and its joint sliders](docs/images/06-assembly-builder.png) |

## Quick start

You need Ubuntu 24.04 with [ROS 2 Jazzy](https://docs.ros.org/en/jazzy/Installation.html), or Ubuntu 22.04 with
[ROS 2 Humble](https://docs.ros.org/en/humble/Installation.html). You also need `python3-venv` or
[uv](https://docs.astral.sh/uv/), and `git`, `curl`, `tar` and `gzip`. Allow about 4 GB of disk space.
Node.js is optional: without `npm`, or with a Node older than 18, `run.sh` downloads its own copy into `.cache/`.

**1. Get the code.** The scripts expect the repository in the `src` folder of a colcon workspace.

```bash
mkdir -p ~/ros2_ws/src && cd ~/ros2_ws/src
git clone https://github.com/tinfoilmoon/robot-description-setup-assistant.git
cd robot-description-setup-assistant
./bootstrap.sh
```

> [!IMPORTANT]
> Do not use `git clone --recurse-submodules`. The robot packages store their meshes gzip-compressed, and git can only
> unpack them with the `daegz` filter, which `bootstrap.sh` sets. If you already cloned that way, run `./bootstrap.sh` to
> repair it. It leaves every file alone that you have changed.

**2. Install the dependencies and build**, once. On Ubuntu 22.04, write `humble` instead of `jazzy`:

```bash
source /opt/ros/jazzy/setup.bash
rosdep install --ignore-src -y --skip-keys parallel_gripper_controller --from-paths \
  rdsa* vendor/{abb,kuka,ur}_robot_descriptions vendor/fanuc_description \
  vendor/kroshu_kuka_robot_descriptions/kuka_{resources,*_support} vendor/motoman_ros2_support_packages \
  vendor/ros2_robotiq_gripper/robotiq_description
BUILD=1 ./bootstrap.sh
```

The skipped package drives a real Robotiq gripper, which this app does not need. The build runs one package at a time, so
it also works on a machine with little memory.

**3. Run it:**

```bash
./run.sh
```

Open <http://127.0.0.1:8000>. The first start takes longer: it sets up Python, builds the web page and downloads the
meshes for the browser.

| Command | Effect |
|---|---|
| `./run.sh 0.0.0.0 8000` | Also reachable from other machines. The app has no login, so use it only on a network you trust |
| `SKIP_MESH_BUNDLE=1 ./run.sh` | Does not download the meshes for the browser. Large robots then load slowly. Meshes already in `meshes-opt/` are used while their source has not changed |
| `ROS_SETUP=<file> ./run.sh` | Uses this `setup.bash` of ROS. Otherwise that of the terminal, or else the newest in `/opt/ros` |

<details>
<summary><b>Build by hand instead of <code>BUILD=1 ./bootstrap.sh</code></b></summary>

```bash
cd ~/ros2_ws
source /opt/ros/jazzy/setup.bash
colcon build --merge-install --symlink-install --parallel-workers 1 \
  --packages-select rdsa rdsa_parts abb_robot_descriptions kuka_extra_descriptions \
    ur_description robotiq_description motoman_resources \
    fanuc_{cr,crx,lrmate,m10,m20,m710,m800,m810,paint,r1000ia,r2000}_description \
    kuka_resources kuka_{agilus,cybertech,fortec,iontec,lbr_iico,lbr_iisy,quantec}_support \
    motoman_{ar2010,gp4,gp7,gp8,gp8l,gp12,gp20hl,gp25,gp50,gp70l,gp88,gp110,gp165r,gp180,gp200r,gp215,gp225}_support \
    motoman_{gp250,hc10,hc20,ma2010,mh5,mh12,mh50,mh110,motomini,mpx1950,ms210,sia5d,sia10d,sia10f,sia20d,sia30d,sia50,up50n}_support
source install/setup.bash
```

`--symlink-install` avoids a second copy of the meshes. Do not build all packages in parallel on a machine with little
memory.

</details>

### Update

```bash
git pull
BUILD=1 ./bootstrap.sh
./run.sh
```

If your copy is older than version 0.2, `bootstrap.sh` asks you to delete the folder `deps/`: the robot packages are in
`vendor/` now. The folders `build/` and `install/` of the workspace still hold packages that are gone. Delete them too.

Also delete `build/` and `install/` when you change from Humble to Jazzy, and then do step 2 of the quick start again.

### Run it in Docker

Docker needs neither ROS 2 nor Ubuntu on your machine. Start the published image:

```bash
docker run --rm --init -p 127.0.0.1:8000:8000 ghcr.io/sshaizkhan/robot-description-setup-assistant:latest
```

Open <http://127.0.0.1:8000>. Each [release](https://github.com/tinfoilmoon/robot-description-setup-assistant/releases)
has an image of its own version, such as `:1.0.0`. To build the image from a clone instead:

```bash
git clone https://github.com/tinfoilmoon/robot-description-setup-assistant.git
cd robot-description-setup-assistant
docker/image.sh build
docker run --rm --init -p 127.0.0.1:8000:8000 rdsa
```

To show the joint states of a robot on your network, replace the `-p` option with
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

On another computer, you need no part of this repository: the README in the package has the commands that get all robot
packages at the right commits, build them and launch the robot.

The robot opens in RViz, with a window that has one slider per joint. `rviz:=false` leaves RViz out. With **Live (ROS)**
switched on, the robot in the browser follows the sliders too.

## The catalog

| Brand | Entries | Package |
|---|--:|---|
| FANUC | 71 | [fanuc_description](https://github.com/FANUC-CORPORATION/fanuc_description), by FANUC |
| KUKA | 56 | [kuka_robot_descriptions](https://github.com/kroshu/kuka_robot_descriptions), by KUKA, and 14 robots in [kuka_extra_descriptions](https://github.com/sshaizkhan/kuka_robot_descriptions) |
| Yaskawa Motoman | 44 | [motoman_ros2_support_packages](https://github.com/Yaskawa-Global/motoman_ros2_support_packages), by Yaskawa |
| ABB | 26 | [abb_robot_descriptions](https://github.com/sshaizkhan/abb_robot_descriptions) |
| Universal Robots | 9 (7 on the website) | [Universal_Robots_ROS2_Description](https://github.com/UniversalRobots/Universal_Robots_ROS2_Description) |
| Robotiq grippers | 2 | [ros2_robotiq_gripper](https://github.com/PickNikRobotics/ros2_robotiq_gripper) (2F-85, 2F-140) |
| Tools | 2 | This repository: vacuum cup, adapter plate |
| Bases | 5 | This repository: floor plate, small and large pedestal, workbench mount, mobile base |

`abb_robot_descriptions` and `kuka_extra_descriptions` also work on their own, without this app. They hold only models under an open license.
Each README lists them with their known issues, and `THIRD_PARTY.md` names the source, the authors and the license of each one.

### Add robots

The app shows the robots of every package in the workspace that has a `catalog.yaml`. A package that follows the usual
naming needs one line per robot:

```yaml
catalog_version: 1
brands:
  acme:
    name: Acme
    parts:
      acme_10: {name: Acme 10, axes: 6, payload_kg: 10, reach_mm: 1400}
```

**[docs/catalog.md](docs/catalog.md)** explains the format, also for packages with other names, grippers and bases.

## How it works

```mermaid
flowchart LR
    Packages["<b>Robot packages</b><br/>xacro, meshes, catalog.yaml"]
    RDSA["<b>rdsa</b><br/>Python: catalog, assembly,<br/>export, web server"]
    Browser["<b>Browser</b><br/>React + three.js"]
    ROS["Robot driver, bag or<br/>downloaded package"]

    Packages --> RDSA
    RDSA <-- "HTTP, WebSocket" --> Browser
    ROS -- "/joint_states" --> RDSA
```

`rdsa` finds the catalogs of the installed packages, writes one xacro file for the parts you chose, and lets `xacro` turn
it into a URDF. The browser draws it, and the download contains the same file. The app needs neither RViz nor MoveIt.

**[docs/architecture.md](docs/architecture.md)** has the details: each step from click to picture, the HTTP addresses,
and the meshes for the browser.

## Repository layout

| Path | Contents |
|---|---|
| `rdsa/` | Python package: `catalog`, `assembly`, `export`, `live`, `server`, `hosted` (writes the website) and `sources` (the commits of the robot packages) |
| `frontend/` | The web page |
| `rdsa_parts/` | Bases and tools, and the catalog data of Universal Robots and Robotiq |
| `vendor/` | Submodules: the robot packages |
| `tools/` | Meshes for the browser, pictures, and the check of the robot packages |
| `tests/` | Tests that use the running app, and unit tests of `tools/`, `bootstrap.sh` and the CI scripts |
| `docker/`, `docs/` | Docker image, documentation |
| `bootstrap.sh`, `run.sh` | Set up, and start the app |

## Limitations

- **Payload, reach and weight are for choosing a robot, not for planning a cell.** They were collected from the
  [RoboDK library](https://robodk.com/library) and compared with the model names and the robot models. What did not fit is left
  out: 1 arm has no reach and 63 have no weight, and filters for these do not find them.
- **The app does not check for collisions.** *Randomize pose* tries up to 60 poses and takes the one in which the parts
  seem to overlap the least, estimated from boxes around the links. *Collision shapes* only shows what the URDF contains.
- **The assembly builder compares only the mass of the gripper with the payload of the arm**, and warns if it is more. No
  warning does not mean that they go together: the adapter, the workpiece, the mounting and the speed count too.
- **An assembly has one arm, one gripper and one base.** Each sits on the flange below it, turned and moved by an
  offset if you like, such as an arm off the middle of a table or on a wall. A cell with two arms is not possible yet.
- **Your own arm must be a URDF.** The browser cannot run `xacro`, so expand a xacro file first.
- **Delta robots are left out.** Their arms form closed loops, which a URDF cannot describe.
- **Some models have known inaccuracies**, for example where a balancer moves beside the arm. Read the README of the robot
  package before you use a model on a real robot.
- **The models of the four large brands have no inertial data.** They suit visualization and kinematics, not dynamics
  simulation.
- **Made for ROS 2 Jazzy.** Humble works too until its support ends in May 2027. CI runs all checks on it once a week.

## Contributing

[CI](.github/workflows/ci.yml) builds the workspace, runs the tests, starts the app, checks every catalog entry and uses
the app in a browser. **[docs/development.md](docs/development.md)** explains how to work on the web page with hot reload,
how to run the tests, what the tools do, and how to publish a release.
**[CONTRIBUTING.md](CONTRIBUTING.md)** says how a change gets in: an issue first, then a pull request with the template.

## License

Released under the [BSD 3-Clause License](LICENSE).

The web page ships the [Draco](https://github.com/google/draco) decoder by Google, from three.js, under the
[Apache License 2.0](LICENSES/Apache-2.0.txt).

The robot models keep the terms of their sources, which are BSD 3-Clause or Apache 2.0. See `THIRD_PARTY.md` in the
[ABB](https://github.com/sshaizkhan/abb_robot_descriptions/blob/master/THIRD_PARTY.md) and
[extra KUKA](https://github.com/sshaizkhan/kuka_robot_descriptions/blob/master/THIRD_PARTY.md) packages, and
[here for Yaskawa](LICENSES/motoman_ros2_support_packages/THIRD_PARTY.md). The models in
[fanuc_description](https://github.com/FANUC-CORPORATION/fanuc_description) are by FANUC, and those in
[KUKA's package](https://github.com/kroshu/kuka_robot_descriptions) by KUKA, both under the Apache License 2.0.
The exceptions are the UR20 and UR30: their meshes are under Universal Robots' terms for graphical documentation, see the
[license section](https://github.com/UniversalRobots/Universal_Robots_ROS2_Description#license) of their package. Product
names are trademarks of their owners. This project is not affiliated with or endorsed by any robot manufacturer.
