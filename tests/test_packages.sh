#!/usr/bin/env bash
# Download packages from a running app, build them and launch them, as a user would.
#
#   tests/test_packages.sh http://127.0.0.1:8000 irb_120_3_0_6 ur3+robotiq_2f85+pedestal_small
#
# An assembly is ARM+GRIPPER+BASE.
# Set SCREENSHOTS to a folder to keep the pictures of RViz.
# Needs a sourced workspace with the description packages, Xvfb and ImageMagick.
set -eo pipefail
[ $# -ge 2 ] || { echo "usage: $0 URL ROBOT|ASSEMBLY..." >&2; exit 2; }
base="$1"
shift
rviz="$(cd "$(dirname "$0")/../tools/robot_check" && pwd)/rviz_screenshot.sh"
[ -z "$SCREENSHOTS" ] || SCREENSHOTS="$(mkdir -p "$SCREENSHOTS" && cd "$SCREENSHOTS" && pwd)"

work="$(mktemp -d)"
launch=""
# Stop the launch and wait until all its processes have ended (at most 15 s), so that the
# next one starts alone.
stop() {
  [ -n "$launch" ] || return 0
  kill -INT -- "-$launch" 2>/dev/null || true
  for _ in $(seq 75); do
    kill -0 -- "-$launch" 2>/dev/null || break
    sleep 0.2
  done
  kill -KILL -- "-$launch" 2>/dev/null || true
  launch=""
}
trap 'stop; rm -rf "$work"' EXIT

mkdir "$work/src"
for robot in "$@"; do
  IFS=+ read -r arm gripper stand <<< "$robot"
  curl -fsS "$base/api/assembly/package?arm=$arm&end_effector=$gripper&base=$stand" \
    -o "$work/package.zip"
  python3 -m zipfile -e "$work/package.zip" "$work/src"
done
cd "$work"
colcon build --parallel-workers 1
# shellcheck disable=SC1091
source install/setup.bash

# Apart from the running app, so that it does not show these poses.
export ROS_DOMAIN_ID=77 ROS_LOCALHOST_ONLY=1
for robot in "$@"; do
  QT_QPA_PLATFORM=offscreen setsid ros2 launch "${robot//+/_}_bringup" view.launch.py \
    rviz:=false > launch.log 2>&1 &
  launch=$!
  # Transforms of the moving links appear only when both nodes work.
  if ! timeout 60 ros2 topic echo --once /tf tf2_msgs/msg/TFMessage > tf.log 2>&1; then
    echo "FAILED: ${robot}_bringup does not publish /tf" >&2
    cat launch.log tf.log >&2
    exit 1
  fi
  echo "ok: ${robot}_bringup builds and publishes its transforms"
  stop
  LAUNCH_FILE=view.launch.py "$rviz" "${robot//+/_}_bringup" \
    "${SCREENSHOTS:-$work}/rviz_${robot//+/_}.png"
done
