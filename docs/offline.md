# Air-gapped installation and verification

This page covers how to prepare RDSA on a connected machine, carry it to a disconnected one, and build and run an
exported ROS 2 package there with no network
([#322](https://github.com/sshaizkhan/robot-description-setup-assistant/issues/322)). For what replies may hold and
how egress is enforced, see [privacy.md](privacy.md).

## Two permissions, two machines

| Permission | Flag | Allows | Never allows |
|---|---|---|---|
| Acquisition | `rdsa-offline prepare --allow-network`, `rdsa-mcp --allow-network` | Downloading the pinned sources | Building or running anything |
| Local execution | `rdsa-mcp --allow-build` | `verify_artifact` `build` and `runtime`: colcon, `rosdep check`, the package's launch file in a workspace of its own | Any download |

The agent's `allow_network: true` asks for acquisition. It is refused (`NETWORK_DISABLED`) unless the operator started
the server with `--allow-network`. A server with `--allow-build` and an offline bundle builds from the bundle and
never falls back to the network. A pin the bundle lacks stops the verification before it starts
(`OFFLINE_PREFLIGHT_FAILED`).

Offline is not the same as trusted. Preflight proves the bytes are the ones that were prepared. It does not prove they
are safe to build. That decision is `--allow-build`.

## 1. Prepare, on an authorized connected machine

```bash
# the pins of the packages you will verify, from their dependencies.repos
rdsa-offline prepare /media/usb/rdsa-bundle --allow-network \
  --repos pedestal_large_bringup/dependencies.repos
```

`prepare` clones each repository at its pinned commit and keeps its files without `.git`. No hook, no filter of the
repository and no script of it runs. The only filter is RDSA's gzip filter for compressed meshes, which is the same as
`vcs import` uses. It then writes `manifest.json`:

- `format` `rdsa-offline-bundle`, `version` 1, an `id` (the digest of all files);
- each source: name, URL, commit and tree digest;
- the sha256 of every file, all paths relative, so the folder can be moved;
- `attribution`: the license files carried along;
- `excluded`: what `--exclude PATTERN` left out (assets you may not redistribute) and links out of the bundle;
- the host architecture, Python version, ROS distribution and the tools the other side needs (`--tool`, default
  colcon and rosdep);
- optional `--wheels FOLDER` (pip wheels) and, for the container profile, `--image REF`, saved by image id.

A URL with a user name, password or token is refused (`BUNDLE_CREDENTIAL_IN_URL`). A pin that is a branch rather than a
commit is refused too. Nothing is written over an existing folder.

The disconnected machine also needs, installed from a local mirror or a pinned image: ROS 2 Jazzy, colcon, rosdep with
its cache (`rosdep update` once, while connected), the system packages the export depends on (`rosdep install` once,
while connected), and RDSA itself (`pip install './rdsa[mcp]'` from wheels).

## 2. Preflight and install, on the disconnected machine

```bash
rdsa-offline preflight /media/usb/rdsa-bundle --repos pedestal_large_bringup/dependencies.repos
rdsa-offline install /media/usb/rdsa-bundle --home ~/.rdsa-offline
```

Preflight only reads files. It checks the manifest version, every file digest, files that are not in the manifest,
the pins of the given `dependencies.repos`, the architecture, ROS, each tool, the Python version (when wheels are
carried), pinned images (`docker image inspect`, never `docker pull`) and that nobody else can write the bundle. Each
item is `PASS`, `FAIL` or `NOT_RUN` with what was expected, what was found, why it is needed and the approved way to
supply it. Exit code 0 means PASS, 1 means something is missing, 2 means the command was refused.

`install` copies a checked bundle to `~/.rdsa-offline/<id>` and points `~/.rdsa-offline/current` at it. The previous
bundle stays.

To roll back: `rdsa-offline rollback --home ~/.rdsa-offline` points `current` at the previous bundle again. To remove
a bundle, delete its `<id>` folder once `current` no longer points at it.

## 3. Verify with no network

```bash
rdsa-mcp --input ~/cell --output ~/rdsa-out \
  --offline-bundle ~/.rdsa-offline/current --allow-build
```

`get_capabilities` shows `execution.build`, `execution.offline` (the bundle and its status) and `execution.egress`.
`preflight_offline` (with an artifact handle) checks the export's own pins. `verify_artifact` `build` and `runtime`
then:

- copy each pinned repository from the bundle after checking its digests (`acquire`);
- check the system dependencies with `rosdep check`, installing nothing;
- build with `colcon --parallel-workers 1`, check that each package comes from this workspace, launch the package and
  compare frames and poses (`check`);
- copy the bundle a second time and compare the files (`again`).

Each command runs in a network namespace of its own (`unshare -rn`) where the system allows it. In a container
started with `--network none`, the container is the isolation. The report records which one (`network_isolation`).
Loopback stays available for ROS.

## Profiles

| Profile | What is pinned | Isolation |
|---|---|---|
| native | ROS from the distribution's packages; sources and wheels in the bundle | `unshare -rn` per command, and the audit hook of rdsa-mcp |
| container | The image by id (`--image`, `docker load -i` from the bundle) | `docker run --network none`, and the audit hook |

Tested on linux x86_64 with ROS 2 Jazzy (`ros:jazzy`). Other architectures need a bundle prepared on that
architecture. Humble is not tested offline.

## What a base-only machine can do

Without ROS, colcon or the bundle, preflight names what is missing. Everything static still works: browsing the
catalog, inspecting descriptions, exporting, and the `generated` and `static` verification levels.

## Limitations

- RDSA does not mirror apt packages. Provide them with a local mirror or the container profile.
- The component lock of #320 is not consumed yet. Until it is, the pins come from the export's `dependencies.repos`.
- The RViz picture step needs a display and is `not_run` offline, as it is elsewhere without one.
