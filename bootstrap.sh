#!/usr/bin/env bash
# One-time setup for a fresh clone of robot-description-setup-assistant.
#
# Why this exists: the robot description submodules store *.dae gzip-compressed
# behind a custom 'daegz' git filter (marked *required*). Without that filter
# configured first, a plain `git clone --recurse-submodules` FAILS or leaves the
# gzipped blobs in the tree. This script registers the filter, initializes the
# submodules so the .dae decompress to real COLLADA, and (optionally) builds the
# ROS workspace.
#
# Usage:
#   git clone https://github.com/sshaizkhan/robot-description-setup-assistant.git
#   cd robot-description-setup-assistant
#   ./bootstrap.sh           # filter + submodules
#   BUILD=1 ./bootstrap.sh   # also colcon build (low-RAM friendly)
#   BUILD=1 BUILD_WORKERS=2 ./bootstrap.sh   # build two packages at a time
#   ./run.sh                 # then start the app
set -eo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
WS="$(cd "$HERE/../.." && pwd)"   # repo lives at <ws>/src/<repo>
# The ROS 2 of this terminal, or else the newest one that is installed.
for distro in "$ROS_DISTRO" jazzy humble; do
  [ -z "$ROS_SETUP" ] || break
  [ ! -f "/opt/ros/$distro/setup.bash" ] || ROS_SETUP="/opt/ros/$distro/setup.bash"
done

# Submodules whose *.dae are stored gzipped behind the daegz filter.
DAEGZ_SUBMODULES=(abb kuka)

# True if the file starts with XML. Pipe to grep (not $()) so binary/gzipped
# .dae don't trip bash's "ignored null byte" warning; -a treats input as text.
is_xml() { head -c 16 "$1" 2>/dev/null | grep -qa '<?xml'; }

# Register the daegz filter in a repo. $1 = "" for the current repo's global
# config (--global), or a submodule path to set it locally there.
set_daegz() {
  if [ -z "$1" ]; then
    git config --global filter.daegz.clean  "gzip -n -9"
    git config --global filter.daegz.smudge "gzip -d"
    git config --global filter.daegz.required true
  else
    git -C "$1" config filter.daegz.clean  "gzip -n -9"
    git -C "$1" config filter.daegz.smudge "gzip -d"
    git -C "$1" config filter.daegz.required true
  fi
}

# Until version 0.2 the robot repositories were in deps/. Git leaves them there, and colcon
# refuses a workspace that has a package twice.
for old in deps/*/; do
  [ -e "$old" ] || continue
  echo "[bootstrap] ERROR: the robot repositories moved from deps/ to vendor/." >&2
  echo "  Nothing uses $HERE/deps any more. Save your own changes in it, delete it and run this again." >&2
  exit 1
done

echo "[bootstrap] registering daegz git filter (global; only affects daegz-tagged files)…"
set_daegz ""

echo "[bootstrap] initializing submodules…"
git submodule sync --recursive
# Shallow: nothing here needs the history of the robot packages.
git submodule update --init --recursive --depth 1 --jobs 4

# Make sure each daegz submodule's .dae are decompressed. Handles both a fresh
# clone (filter now applies) and a prior bad clone (re-materialize gzipped ones).
for s in "${DAEGZ_SUBMODULES[@]}"; do
  d="vendor/${s}_robot_descriptions"
  [ -e "$d/.git" ] || continue
  set_daegz "$d"
  sample="$(find "$d" -name '*.dae' -print -quit 2>/dev/null || true)"
  [ -n "$sample" ] || continue
  if ! is_xml "$sample"; then
    echo "[bootstrap] re-materializing gzipped .dae in $d…"
    find "$d" -name '*.dae' -delete
    git -C "$d" checkout -- .
  fi
done

sample="$(find vendor/abb_robot_descriptions -name '*.dae' -print -quit 2>/dev/null || true)"
if [ -n "$sample" ] && is_xml "$sample"; then
  echo "[bootstrap] OK: .dae meshes are real COLLADA."
else
  echo "[bootstrap] WARNING: .dae still not decompressed — check 'gzip' is installed and the daegz filter." >&2
fi

PKGS=(
  rdsa rdsa_parts
  abb_robot_descriptions kuka_extra_descriptions
  kuka_resources kuka_{agilus,cybertech,fortec,iontec,lbr_iico,lbr_iisy,quantec}_support
  ur_description robotiq_description
  fanuc_{cr,crx,lrmate,m10,m20,m710,m800,m810,paint,r1000ia,r2000}_description
  motoman_resources
  motoman_{ar2010,gp4,gp7,gp8,gp8l,gp12,gp20hl,gp25,gp50,gp70l,gp88,gp110,gp165r,gp180,gp200r,gp215,gp225}_support
  motoman_{gp250,hc10,hc20,ma2010,mh5,mh12,mh50,mh110,motomini,mpx1950,ms210,sia5d,sia10d,sia10f,sia20d,sia30d,sia50,up50n}_support
)

if [ "${BUILD:-0}" = "1" ]; then
  [ -f "$ROS_SETUP" ] || { echo "[bootstrap] ERROR: ROS 2 not found: ${ROS_SETUP:-/opt/ros} (set ROS_SETUP=...)"; exit 1; }
  echo "[bootstrap] building ROS workspace at $WS (${BUILD_WORKERS:-1} package(s) at a time)…"
  # shellcheck disable=SC1090
  source "$ROS_SETUP"
  ( cd "$WS" && colcon build --merge-install --symlink-install \
      --parallel-workers "${BUILD_WORKERS:-1}" --packages-select "${PKGS[@]}" )
  echo "[bootstrap] build done."
  cat <<EOF

[bootstrap] Next:
  ./run.sh                 # → http://127.0.0.1:8000  (auto-downloads the GLB mesh bundle)
EOF
else
  cat <<EOF

[bootstrap] Submodules ready. Next:
  1. Build the workspace (or re-run as: BUILD=1 ./bootstrap.sh):
       cd "$WS"
       source "${ROS_SETUP:-/opt/ros/jazzy/setup.bash}"
       colcon build --merge-install --symlink-install --parallel-workers 1 \\
         --packages-select ${PKGS[*]}
  2. Start the app (auto-downloads the prebuilt GLB mesh bundle):
       cd "$HERE" && ./run.sh
EOF
fi
