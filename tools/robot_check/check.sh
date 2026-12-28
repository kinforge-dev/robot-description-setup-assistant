#!/usr/bin/env bash
# Check a robot package, such as vendor/abb_robot_descriptions. Its own CI runs the same.
#
#   tools/robot_check/check.sh PACKAGE_FOLDER [SIZE_LIMIT_MB]
#
# Needs a sourced workspace with the package, and python3-numpy, python3-pytest and
# liburdfdom-tools.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$1"
"$here/check-packed.sh"
[ -z "${2:-}" ] || "$here/check-size.sh" "$2"

# The tests of the package itself, such as the directions of its joints, are in its test folder.
tests=("$here")
[ ! -d test ] || tests+=("$PWD/test")
ROBOT_PACKAGE="$PWD" PYTHONPATH="$here:$here/../../rdsa:${PYTHONPATH:-}" PYTHONDONTWRITEBYTECODE=1 \
  exec python3 -m pytest -q -p no:launch_testing -p no:launch_ros -p no:cacheprovider \
  --import-mode=importlib "${tests[@]}"
