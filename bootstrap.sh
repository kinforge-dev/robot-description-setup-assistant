#!/usr/bin/env bash
# One-time setup for a fresh clone of robot-description-setup-assistant.
#
# Why this exists: the robot description submodules store *.dae gzip-compressed
# behind a custom 'daegz' git filter (marked *required*). Without that filter
# configured first, a plain `git clone --recurse-submodules` FAILS or leaves the
# gzipped blobs in the tree. This script initializes the submodules with the filter,
# so the .dae decompress to real COLLADA, and (optionally) builds the ROS workspace.
# It never overwrites a file that you have changed.
#
# Usage:
#   git clone https://github.com/kinforge-dev/robot-description-setup-assistant.git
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

DAEGZ=(-c "filter.daegz.clean=gzip -n -9" -c "filter.daegz.smudge=gzip -d" -c filter.daegz.required=true)

is_gzipped() { [ "$(head -c 2 "$1" | od -An -tx1 | tr -d ' ')" = 1f8b ]; }

# Unpack the meshes of a submodule that were checked out without the filter. Touches only files
# that are exactly as git stores them, so no edit is lost. Returns 1 if a compressed one stays.
unpack_meshes() {
  local repo="$1" entry path stored kept failed=0
  while IFS= read -r -d '' entry; do
    path="$repo/${entry#*$'\t'}"
    if [ ! -f "$path" ] || [ -L "$path" ] || ! is_gzipped "$path"; then continue; fi
    stored="$(cut -d ' ' -f 2 <<< "${entry%%$'\t'*}")"
    if [ "$(git -C "$repo" hash-object --no-filters -- "${entry#*$'\t'}")" != "$stored" ]; then
      echo "[bootstrap] WARNING: left alone, because it was changed: $path" >&2
      echo "  It is compressed. Unpack it: gzip -d < FILE > NEW_FILE" >&2
      failed=1
      continue
    fi
    # git writes a file only if it is gone or changed. Until it has, keep the old one.
    kept="$(mktemp "$path.XXXXXX")"
    mv -f "$path" "$kept"
    if git -C "$repo" "${DAEGZ[@]}" checkout-index -q -u -- "${entry#*$'\t'}" && [ -f "$path" ]; then
      rm -f "$kept"
    else
      mv -f "$kept" "$path"
      echo "[bootstrap] WARNING: could not unpack $path" >&2
      failed=1
    fi
  done < <(git -C "$repo" ls-files -z --stage -- '*.dae')
  return "$failed"
}

# Until version 0.2 the robot repositories were in deps/. Git leaves them there, and colcon
# refuses a workspace that has a package twice.
for old in deps/*/; do
  [ -e "$old" ] || continue
  echo "[bootstrap] ERROR: the robot repositories moved from deps/ to vendor/." >&2
  echo "  Nothing uses $HERE/deps any more. Save your own changes in it, delete it and run this again." >&2
  exit 1
done

echo "[bootstrap] initializing submodules…"
git submodule sync --recursive
# Shallow: nothing here needs the history of the robot packages. With the filter, which the
# submodules do not know before they are cloned.
git "${DAEGZ[@]}" submodule update --init --recursive --depth 1 --jobs 4

meshes=OK
for s in "${DAEGZ_SUBMODULES[@]}"; do
  d="vendor/${s}_robot_descriptions"
  [ -e "$d/.git" ] || continue
  # For every later git command in the submodule.
  git -C "$d" config filter.daegz.clean "gzip -n -9"
  git -C "$d" config filter.daegz.smudge "gzip -d"
  git -C "$d" config filter.daegz.required true
  unpack_meshes "$d" || meshes=""
done
if [ -n "$meshes" ]; then
  echo "[bootstrap] OK: the meshes are unpacked."
else
  echo "[bootstrap] WARNING: some meshes are still compressed, see above. Is 'gzip' installed?" >&2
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
