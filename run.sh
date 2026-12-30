#!/usr/bin/env bash
# Start the app: one Python program that serves the web page, the catalog and the models.
#
# Usage: ./run.sh [host] [port]
#   host default 127.0.0.1 (use 0.0.0.0 to expose on the LAN)
#   port default 8000
#
# Env toggles:
#   ROS_SETUP=...       path to the setup.bash of ROS (default: the one in /opt/ros)
#   SKIP_MESH_BUNDLE=1  do not get the small meshes for the browser
#
# This script does NOT run `colcon build` (low-RAM machine). Build the workspace once
# yourself with BUILD=1 ./bootstrap.sh.
#
# Note: `set -u` is intentionally NOT used — ROS setup.bash references unbound variables.
set -eo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST="${1:-127.0.0.1}"
PORT="${2:-8000}"
WS="$(cd "$HERE/../.." && pwd)"          # repo is <ws>/src/<repo>; <ws> is two up
# The ROS 2 of this terminal, or else the newest one that is installed.
for distro in "$ROS_DISTRO" jazzy humble; do
  [ -z "$ROS_SETUP" ] || break
  [ ! -f "/opt/ros/$distro/setup.bash" ] || ROS_SETUP="/opt/ros/$distro/setup.bash"
done
FRONTEND="$HERE/frontend"
VENV="$HERE/rdsa/.venv"
# Local Node toolchain (auto-bootstrapped if npm is absent).
NODE_VERSION="${NODE_VERSION:-24.24.0}"
NODE_DIR="$HERE/.cache/node-v${NODE_VERSION}"

# --- 1. ROS environment ----------------------------------------------------
[ -f "$ROS_SETUP" ] || { echo "[run] ERROR: ROS 2 not found: ${ROS_SETUP:-/opt/ros} (set ROS_SETUP=...)"; exit 1; }
# shellcheck disable=SC1090
source "$ROS_SETUP"
if [ ! -f "$WS/install/share/rdsa_parts/catalog.yaml" ]; then
  echo "[run] ERROR: workspace not built at $WS/install"
  echo "      Build it first: BUILD=1 $HERE/bootstrap.sh"
  exit 1
fi
# shellcheck disable=SC1091
source "$WS/install/setup.bash"

# --- 2. Python packages of the web server ----------------------------------
# The folder has the version in its name, so another ROS 2 with another Python installs them again.
PYTHON_LIB="$VENV/lib/$(python3 -c 'import sys; print("python%d.%d" % sys.version_info[:2])')"
if [ ! -f "$VENV/.ready" ] || [ ! -d "$PYTHON_LIB" ] \
  || [ "$HERE/rdsa/requirements.txt" -nt "$VENV/.ready" ]; then
  echo "[run] installing the Python packages of the web server..."
  # The system packages are visible inside, for rclpy and ament.
  # uv also works where python3-venv is not installed.
  if command -v uv >/dev/null 2>&1; then
    uv venv --allow-existing --system-site-packages --python "$(command -v python3)" "$VENV"
    uv pip install --python "$VENV/bin/python" -r "$HERE/rdsa/requirements.txt"
  else
    python3 -m venv --system-site-packages "$VENV"
    "$VENV/bin/python" -m pip install -r "$HERE/rdsa/requirements.txt"
  fi
  touch "$VENV/.ready"
fi

# Ensure an `npm` is on PATH for the frontend build. Uses a system npm if
# present and its Node is new enough; otherwise downloads a local Node into .cache/
# (no sudo, no system changes) and adds it to PATH. Reused on subsequent runs.
NODE_MIN=22 # older ones have reached end of life. Ubuntu 22.04 has Node 12
node_ok() {
  command -v npm >/dev/null 2>&1 \
    && [ "$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)" -ge "$NODE_MIN" ]
}
ensure_node() {
  if node_ok; then return 0; fi
  if command -v npm >/dev/null 2>&1; then
    echo "[run] the system Node $(node --version 2>/dev/null) is older than $NODE_MIN; using a local one"
  fi
  if [ -x "$NODE_DIR/bin/npm" ]; then
    export PATH="$NODE_DIR/bin:$PATH"; return 0
  fi
  local os arch
  case "$(uname -s)" in
    Linux) os=linux ;;
    Darwin) os=darwin ;;
    *) echo "[run] ERROR: npm not found; auto-install unsupported on $(uname -s). Install Node >=22."; return 1 ;;
  esac
  case "$(uname -m)" in
    x86_64|amd64) arch=x64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) echo "[run] ERROR: npm not found; auto-install unsupported on $(uname -m). Install Node >=22."; return 1 ;;
  esac
  local url="https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-${os}-${arch}.tar.gz"
  echo "[run] npm not found — installing local Node ${NODE_VERSION} (${os}-${arch}, no sudo)…"
  # Into another folder first, so that a download that breaks off leaves nothing to reuse.
  rm -rf "$NODE_DIR.part" && mkdir -p "$NODE_DIR.part"
  if ! curl -fsSL "$url" | tar -xz -C "$NODE_DIR.part" --strip-components=1; then
    rm -rf "$NODE_DIR.part"
    echo "[run] ERROR: failed to download Node from $url"; return 1
  fi
  rm -rf "$NODE_DIR" && mv "$NODE_DIR.part" "$NODE_DIR"
  export PATH="$NODE_DIR/bin:$PATH"
  node_ok || { echo "[run] ERROR: local Node bootstrap failed"; return 1; }
  echo "[run] local Node ready: $(node --version), npm $(npm --version)"
}

# --- 3. web page -------------------------------------------------------------
# True if there is no built page, or a source file is newer than it.
page_is_old() {
  [ -f "$FRONTEND/dist/index.html" ] || return 0
  [ -n "$(find "$FRONTEND" \( -name node_modules -o -name dist -o -name '*.tsbuildinfo' \) -prune \
    -o -type f -newer "$FRONTEND/dist/index.html" -print -quit)" ]
}
if page_is_old; then
  ensure_node || { echo "[run] ERROR: no npm and could not bootstrap Node"; exit 1; }
  echo "[run] building the web page..."
  # `npm ci` installs strictly from package-lock.json and never rewrites it.
  ( cd "$FRONTEND" && npm ci && npm run build )
fi

# --- 4. small meshes for the browser ----------------------------------------
# Downloads the bundle that belongs to these meshes and this converter, or converts them here.
if [ "${SKIP_MESH_BUNDLE:-0}" != "1" ]; then
  bash "$HERE/tools/mesh-bundle.sh" fetch \
    || echo "[run] mesh bundle unavailable — the viewer loads the large source meshes" \
            "(SKIP_MESH_BUNDLE=1 to silence)"
elif [ -d "$HERE/meshes-opt" ] && [ -z "${RDSA_SOURCES:-}" ]; then
  # Without a download, but still without the meshes of files that have changed since. Not in
  # the Docker image (RDSA_SOURCES is set): its meshes were made for it, and it has no git.
  python3 "$HERE/tools/mesh_files.py" prune "$HERE/meshes-opt" > /dev/null \
    || echo "[run] could not check meshes-opt/ — the viewer may show old meshes"
fi

# --- 5. the app --------------------------------------------------------------
echo "[run]   open:  http://${HOST}:${PORT}"
[ "$HOST" != "0.0.0.0" ] || echo "[run]   (also reachable from the other machines of this network)"
echo "[run] Ctrl-C to stop."
exec "$VENV/bin/python" -m rdsa.server --host "$HOST" --port "$PORT" \
  --page "$FRONTEND/dist" --meshes "$HERE/meshes-opt"
