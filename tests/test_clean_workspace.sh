#!/usr/bin/env bash
# Use downloaded packages on a computer that has only ROS 2, as their README says.
#
#   tests/test_clean_workspace.sh irb_120_3_0_6_bringup.zip ur3_robotiq_2f85_bringup.zip
#
# Each ZIP is built and checked alone, in a workspace and a process of its own: see
# clean_workspace.py, which this runs. Needs ROS 2 without other robot packages, vcstool, rosdep
# and colcon, and Xvfb and ImageMagick for RViz. Set WORKSPACE to a new folder to keep the
# workspaces, REPORTS to a folder for the report of each package, SCREENSHOTS to keep the
# pictures of RViz, and SKIP_ROSDEP=1 where the dependencies are installed already and rosdep
# cannot run. Other arguments, such as --expect FILE, go to clean_workspace.py.
set -eo pipefail
[ $# -ge 1 ] || { echo "usage: $0 ZIP..." >&2; exit 2; }
exec python3 "$(cd "$(dirname "$0")" && pwd)/clean_workspace.py" "$@"
