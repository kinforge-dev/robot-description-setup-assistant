#!/usr/bin/env bash
# Runs the Isaac Sim (#256) and Isaac Lab (#259) verifications on a GPU VM, step by step.
# Resumable: each step writes $OUT/<step>.done and its evidence, and is skipped when it is
# there, so a spot VM that Google stops loses at most the step it was in. Copy $OUT off the VM
# after each step (the caller does: gcloud compute scp --recurse).
#
#   ISAAC_EULA=accepted tools/isaac_gpu_run.sh [out-dir]
#
# Installs, in a venv under ~/isaac: isaacsim 6.2.0 from pypi.nvidia.com and Isaac Lab v3.0.0
# from github.com/isaac-sim/IsaacLab. Needs Ubuntu 22.04/24.04, Python 3.12, an NVIDIA RTX GPU.
set -euo pipefail
OUT=${1:-$HOME/isaac-evidence}
REPO=$(cd "$(dirname "$0")/.." && pwd)
VENV=$HOME/isaac/venv
mkdir -p "$OUT"
step() { [ -f "$OUT/$1.done" ] && { echo "skip $1"; return 1; }; echo "== $1"; return 0; }
done_() { date -u +%FT%TZ > "$OUT/$1.done"; }

if [ "${ISAAC_EULA:-}" != accepted ]; then
  echo "Isaac Sim asks to accept the NVIDIA Omniverse EULA; set ISAAC_EULA=accepted once the"
  echo "owner of this machine has agreed to it." >&2
  exit 2
fi
export OMNI_KIT_ACCEPT_EULA=YES

if step system; then  # libraries Isaac Sim's kit loads that Ubuntu's cloud images leave out
  sudo apt-get update -q > "$OUT/system.log" 2>&1
  sudo apt-get install -y -q python3.12-venv libgomp1 libglu1-mesa >> "$OUT/system.log" 2>&1
  done_ system
fi

if step gpu; then
  nvidia-smi > "$OUT/nvidia-smi.txt"; free -g > "$OUT/memory.txt"; df -h / > "$OUT/disk.txt"
  done_ gpu
fi

if step install_sim; then
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install -q --upgrade pip
  "$VENV/bin/pip" install "isaacsim[all,extscache]==6.2.0" --extra-index-url https://pypi.nvidia.com \
    > "$OUT/install_sim.log" 2>&1
  "$VENV/bin/pip" freeze > "$OUT/pip-freeze-sim.txt"
  done_ install_sim
fi

# RDSA runs in a venv of its own and starts Isaac Sim's Python as a subprocess: usd-core (which
# RDSA needs) in Isaac's venv shadows Isaac's OpenUSD, and Isaac logs that as an [Error].
RVENV=$HOME/isaac/rdsa-venv
if step split_venv; then
  if "$VENV/bin/pip" show -q usd-core 2>/dev/null; then  # a venv from the first script version
    "$VENV/bin/pip" uninstall -y usd-core > "$OUT/split_venv.log" 2>&1
    ex=$("$VENV/bin/pip" show usd-exchange 2>/dev/null | awk '/^Version/{print $2}')
    [ -z "$ex" ] || "$VENV/bin/pip" install -q --force-reinstall --no-deps "usd-exchange==$ex" \
      --extra-index-url https://pypi.nvidia.com >> "$OUT/split_venv.log" 2>&1
  fi
  python3 -m venv "$RVENV"
  "$RVENV/bin/pip" install -q --upgrade pip
  "$RVENV/bin/pip" install -q -r "$REPO/rdsa/requirements.txt" -r "$REPO/rdsa/requirements-sim.txt"
  "$RVENV/bin/pip" freeze > "$OUT/pip-freeze-rdsa.txt"
  done_ split_venv
fi
export RDSA_ISAAC_SIM_PYTHON=$VENV/bin/python PYTHONPATH=$REPO/rdsa

"$RVENV/bin/python" -m rdsa.verify.isaac > "$OUT/probe.json" || true  # every run, cheap

run() {  # run <step> <python file>: one verification, its evidence kept under $OUT/<step>.
  # Checks are cheap next to the installs, so they run every time and write no .done file.
  local name=$1; shift
  echo "== $name"
  rm -rf "${OUT:?}/$name"  # a check starts from an empty folder, also on a rerun
  RDSA_ISAAC_EVIDENCE=$OUT/$name "$RVENV/bin/python" "$@" > "$OUT/$name.json" \
    2> "$OUT/$name.stderr" || echo "$name exited $?" >> "$OUT/$name.stderr"
}
# Pictures for the PRs, last and optional (RENDER=0 skips them): the fixed arm at each
# reference pose, and a short sweep through them as an MP4.
render() {
  echo "== render"
  rm -rf "${OUT:?}/render"
  command -v ffmpeg > /dev/null || sudo apt-get install -y -q ffmpeg > "$OUT/ffmpeg.log" 2>&1 || true
  ROBOT=$OUT/isaac_sim_fixed/artifact
  MOTION=()
  if [ -n "${CATALOG_BUNDLE:-}" ]; then
    ROBOT=$OUT/catalog/artifact
    # The motion MoveIt planned for this robot, when there is one (tools/motions/).
    [ ! -f "${RENDER_MOTION:-}" ] || MOTION=("$RENDER_MOTION")
  fi
  timeout 420 "$VENV/bin/python" "$REPO/tools/isaac_render.py" "$ROBOT" \
    "$OUT/render" "${MOTION[@]}" > "$OUT/render.log" 2>&1 || echo "render exited $?" >> "$OUT/render.log"
  if [ -d "$OUT/render/sweep" ] && command -v ffmpeg > /dev/null; then
    ffmpeg -y -loglevel error -framerate 30 -i "$OUT/render/sweep/frame_%04d.png" \
      -c:v libx264 -pix_fmt yuv420p -crf 23 "$OUT/render/sweep.mp4" >> "$OUT/render.log" 2>&1 || true
  fi
}

# ONLY=lab runs just Isaac Lab. ONLY=catalog runs just the catalog check and its pictures, then
# Isaac Lab: on a spot VM that
# may be preempted within minutes, the wanted result comes first.
if [ "${ONLY:-}" = catalog ] && [ -n "${CATALOG_BUNDLE:-}" ]; then
  run catalog "$REPO/tools/isaac_catalog_check.py" "$CATALOG_BUNDLE" "$OUT/catalog/artifact"
fi
if [ -z "${ONLY:-}" ]; then
  run isaac_sim_fixed "$REPO/tools/isaac_gpu_check.py" isaac fixed
  run isaac_sim_floating "$REPO/tools/isaac_gpu_check.py" isaac floating
fi

if step install_lab; then
  [ -d "$HOME/isaac/IsaacLab" ] || git clone --depth 1 --branch v3.0.0 \
    https://github.com/isaac-sim/IsaacLab.git "$HOME/isaac/IsaacLab"
  (cd "$HOME/isaac/IsaacLab" && "$VENV/bin/pip" install -e source/isaaclab \
     -e source/isaaclab_physx > "$OUT/install_lab.log" 2>&1)
  "$VENV/bin/pip" freeze > "$OUT/pip-freeze-lab.txt"
  done_ install_lab
fi
# pip install -e of the Lab sources installs none of its third-party packages: Lab 3.0 lists
# them in the checkout's root pyproject.toml for ./isaaclab.sh -i. These are the generic ones
# the isaaclab core imports (lazy_loader first); torch, warp and pxr come with Isaac Sim.
if step lab_deps; then
  "$VENV/bin/pip" install "lazy_loader>=0.4" "prettytable>=3.3.0" psutil "gymnasium>=1.2.0" \
    einops filelock Jinja2 packaging rich "tqdm>=4.67.1" hydra-core "h5py>=3.15.0" \
    "scipy>=1.11.0" "matplotlib>=3.10.3" "trimesh>=4.6.8" toml > "$OUT/lab_deps.log" 2>&1
  "$VENV/bin/pip" uninstall -y usd-core >> "$OUT/lab_deps.log" 2>&1 || true  # never beside Isaac's
  "$VENV/bin/pip" freeze > "$OUT/pip-freeze-lab.txt"
  done_ lab_deps
fi
# Lab 3.0's AppLauncher imports every physics backend (isaaclab_newton, isaaclab_ov, ...), so
# the core alone does not start: install the whole checkout with Lab's own installer, into the
# Isaac venv (isaaclab.sh uses $VIRTUAL_ENV), then take usd-core out again.
if [ "${SKIP_LAB_INSTALL:-0}" != 1 ] && step lab_install; then
  sudo dpkg --configure -a > "$OUT/lab_install.log" 2>&1 || true  # after a preempted apt run
  if (cd "$HOME/isaac/IsaacLab" && VIRTUAL_ENV=$VENV PATH=$VENV/bin:$PATH \
        ./isaaclab.sh --install >> "$OUT/lab_install.log" 2>&1); then
    "$VENV/bin/pip" uninstall -y usd-core >> "$OUT/lab_install.log" 2>&1 || true
    done_ lab_install
  else
    echo "isaaclab.sh --install exited $?" >> "$OUT/lab_install.log"
    "$VENV/bin/pip" uninstall -y usd-core >> "$OUT/lab_install.log" 2>&1 || true
  fi
  "$VENV/bin/pip" freeze > "$OUT/pip-freeze-lab.txt"
fi
if [ "${ONLY:-}" = lab ] && [ "${RENDER:-}" = 1 ]; then render; fi  # pictures first: short
[ "${ONLY:-}" = catalog ] || run isaac_lab "$REPO/tools/isaac_gpu_check.py" lab fixed
# A catalog assembly as well, when CATALOG_BUNDLE names its URDF bundle (see
# tools/isaac_catalog_check.py): the real UR10e + Robotiq 2F-85 with its meshes.
if [ -n "${CATALOG_BUNDLE:-}" ] && [ -z "${ONLY:-}" ]; then
  run catalog "$REPO/tools/isaac_catalog_check.py" "$CATALOG_BUNDLE" "$OUT/catalog/artifact"
fi
echo "checks done"  # the caller copies the check results off before the pictures start
if [ "${RENDER:-1}" != 0 ] && [ "${ONLY:-}" != lab ]; then render; fi

[ "${ONLY:-}" != catalog ] || run isaac_lab "$REPO/tools/isaac_gpu_check.py" lab fixed
echo "evidence in $OUT"
