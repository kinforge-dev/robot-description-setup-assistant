#!/usr/bin/env bash
# Launch a robot in RViz on a virtual display, fail on errors, save a screenshot.
#
#   rviz_screenshot.sh PACKAGE OUT.png [launch arguments...]
#
# LAUNCH_FILE is the launch file of the package, view_robot.launch.py if not set.
# Needs a sourced workspace, Xvfb and ImageMagick.
set -euo pipefail

package="$1"
out="$2"
shift 2
launch_file="${LAUNCH_FILE:-view_robot.launch.py}"
log="${out%.png}.log"
export LIBGL_ALWAYS_SOFTWARE=1 QT_X11_NO_MITSHM=1

exec 3< <(exec Xvfb -displayfd 1 -screen 0 1280x960x24 2>/dev/null)
xvfb=$!
read -r -u 3 -t 20 display
export DISPLAY=":$display"

setsid ros2 launch "$package" "$launch_file" "$@" >"$log" 2>&1 &
launch=$!
cleanup() {
  set +e
  kill -INT -- "-$launch" 2>/dev/null && sleep 3
  kill -KILL -- "-$launch" 2>/dev/null
  kill "$xvfb" 2>/dev/null
}
trap cleanup EXIT

for _ in $(seq 60); do
  grep -q "OpenGl version" "$log" && break
  kill -0 "$launch" 2>/dev/null || break
  sleep 1
done
# RViz has drawn the meshes once two screenshots 2 s apart are the same (at most 60 s).
previous=""
for _ in $(seq 30); do
  sleep 2
  import -window root "$out"
  now="$(md5sum < "$out")"
  [ "$now" = "$previous" ] && break
  previous="$now"
  kill -0 "$launch" 2>/dev/null || break
done

if ! kill -0 "$launch" 2>/dev/null || ! grep -q "OpenGl version" "$log" ||
  grep -qE "process has died|Could not load|Error retrieving|\[(ERROR|FATAL)\]" "$log"; then
  cat "$log"
  echo "FAILED: $package $launch_file $*" >&2
  exit 1
fi
echo "OK: $out"
