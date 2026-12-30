#!/usr/bin/env bash
# Use downloaded packages on a computer that has only ROS 2, as their README says.
#
#   tests/test_clean_workspace.sh irb_120_3_0_6_bringup.zip ur3_robotiq_2f85_bringup.zip
#
# Runs the commands of each README in an empty workspace. Needs a sourced ROS 2 without other
# robot packages, vcstool, rosdep and colcon, and Xvfb and ImageMagick for RViz. Set WORKSPACE to
# a new folder to keep the workspace, SCREENSHOTS to keep the pictures of RViz, and
# SKIP_ROSDEP=1 where the dependencies are installed already and rosdep cannot run.
set -eo pipefail
[ $# -ge 1 ] || { echo "usage: $0 ZIP..." >&2; exit 2; }
here="$(cd "$(dirname "$0")" && pwd)"
zips=()
for zip in "$@"; do zips+=("$(realpath "$zip")"); done
[ -z "$SCREENSHOTS" ] || SCREENSHOTS="$(mkdir -p "$SCREENSHOTS" && cd "$SCREENSHOTS" && pwd)"
if [ -n "$WORKSPACE" ]; then
  mkdir -p "$WORKSPACE"
  [ -z "$(ls -A "$WORKSPACE")" ] || { echo "$WORKSPACE is not empty" >&2; exit 2; }
else
  WORKSPACE="$(mktemp -d)"
  trap 'rm -rf "$WORKSPACE"' EXIT
fi
for package in rdsa rdsa_parts ur_description abb_robot_descriptions robotiq_description; do
  if ros2 pkg prefix "$package" > /dev/null 2>&1; then
    echo "This is no clean computer: it has $package" >&2
    exit 2
  fi
done

mkdir -p "$WORKSPACE/src"
cd "$WORKSPACE"
export ROS_DOMAIN_ID=78 ROS_LOCALHOST_ONLY=1
for zip in "${zips[@]}"; do
  package="$(basename "$zip" .zip)"
  echo "== $package"
  python3 -m zipfile -e "$zip" src
  # The first block of commands in the README. The second one launches it. Only the commands
  # that RDSA writes are run: a README of another origin is refused (#239).
  python3 "$here/readme_commands.py" "src/$package/README.md" "$package" > commands.sh
  if [ -n "$SKIP_ROSDEP" ]; then sed -i '/^rosdep /d' commands.sh; fi
  cat commands.sh
  bash -eo pipefail commands.sh
  # shellcheck disable=SC1091
  source install/setup.bash
  python3 "$here/check_package.py" "$package"
  if command -v Xvfb > /dev/null; then
    LAUNCH_FILE=view.launch.py "$here/../tools/robot_check/rviz_screenshot.sh" "$package" \
      "${SCREENSHOTS:-$WORKSPACE}/clean_$package.png"
  fi
done

echo "== the same commits again"
for zip in "${zips[@]}"; do
  file="src/$(basename "$zip" .zip)/dependencies.repos"
  vcs import src < "$file" > /dev/null
  python3 - "$file" << 'END'
import subprocess
import sys

import yaml

for name, source in yaml.safe_load(open(sys.argv[1]))["repositories"].items():
    commit = subprocess.run(["git", "-C", f"src/{name}", "rev-parse", "HEAD"], check=True,
                            capture_output=True, text=True).stdout.strip()
    assert commit == source["version"], f"{name} is at {commit}, not {source['version']}"
    print(f"{name}: {commit}")
END
done
