#!/usr/bin/env bash
# Optimized-mesh (GLB) bundle management.
#
# The web viewer needs compact Draco-compressed .glb meshes (see optimize_meshes.py), but generating them is slow. So CI generates them and publishes them as a GitHub
# pre-release named meshes-<id>; end users just download it. The id is made of the
# contents of the meshes, the converter and the license texts (see mesh_files.py), so a new
# bundle is only needed when one of those changes.
#
# Subcommands:
#   hash    print the bundle id
#   fetch   ensure meshes-opt/ matches the current id: reuse, else download. If that
#           bundle is not published, keep the unchanged meshes of the newest one; the
#           viewer shows the source meshes for the rest. Offline: generate locally
#   build   generate the missing GLBs in meshes-opt/ via optimize_meshes.py
#   download  like fetch, but never generate: exit code 1 if meshes are missing (CI)
#   reuse   get the meshes that an earlier CI run converted, not published yet (CI)
#   pack    tar.gz meshes-opt/ -> meshes-opt.tar.gz
#
# Env:
#   RDSA_REPO_SLUG   owner/repo to download release assets from
#                    (default kinforge-dev/robot-description-setup-assistant)
#   MESH_JOBS        packages to convert at the same time (default 1: needs little RAM)
#   GH_TOKEN         optional, for a private repo or many requests
set -eo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # repo root
OUT="$HERE/meshes-opt"
HASH_FILE="$OUT/.bundle-hash"
ARCHIVE="$HERE/meshes-opt.tar.gz"
CONVERTER="$HERE/tools/optimize_meshes.py"
REPO_SLUG="${RDSA_REPO_SLUG:-kinforge-dev/robot-description-setup-assistant}"

say() { echo "[mesh-bundle] $*"; }
mesh_files() { python3 "$HERE/tools/mesh_files.py" "$@"; }
# The converter leaves its Draco files readable by their owner alone, and tar keeps that.
# Others must read them too: the Docker image runs as a user of its own.
readable() { chmod -R u+rwX,go+rX "$1"; }

get() {
  if [ -n "${GH_TOKEN:-}" ]; then
    curl -fsSL --retry 3 -H "Authorization: Bearer $GH_TOKEN" "$@"
  else
    curl -fsSL --retry 3 "$@"
  fi
}

# Replace meshes-opt/ with the bundle published under this tag.
download() {
  local tag="$1" tmp ok=0
  tmp="$(mktemp -d)"
  # Prefer the gh CLI: it is signed in, so this also works for a private repo.
  if command -v gh >/dev/null 2>&1 \
      && gh release download "$tag" --repo "$REPO_SLUG" \
           --pattern meshes-opt.tar.gz --dir "$tmp" 2>/dev/null; then
    ok=1
  elif get -o "$tmp/meshes-opt.tar.gz" 2>/dev/null \
      "https://github.com/$REPO_SLUG/releases/download/$tag/meshes-opt.tar.gz"; then
    ok=1
  fi
  if [ "$ok" = 1 ] && mkdir "$tmp/new" && tar -xzf "$tmp/meshes-opt.tar.gz" -C "$tmp/new" \
      && readable "$tmp/new"; then
    rm -rf "$OUT"
    mv "$tmp/new" "$OUT"
  else
    ok=0
  fi
  rm -rf "$tmp"
  [ "$ok" = 1 ]
}

# Tag of the newest bundle.
newest_tag() {
  get "https://api.github.com/repos/$REPO_SLUG/releases?per_page=50" 2>/dev/null | python3 -c '
import json, sys
bundles = [r for r in json.load(sys.stdin) if r["tag_name"].startswith("meshes-")]
print(max(bundles, key=lambda r: r["published_at"])["tag_name"] if bundles else "")' 2>/dev/null
}

# Get the exact bundle. Else leave the unchanged meshes of another one and return 1.
get_bundle() {
  local hash="$1" tag
  if [ -f "$OUT/manifest.json" ] && [ "$(cat "$HASH_FILE" 2>/dev/null)" = "$hash" ]; then
    say "meshes-opt up to date ($hash)"
    return 0
  fi
  say "need bundle $hash"
  if download "meshes-$hash"; then
    echo "$hash" > "$HASH_FILE"
    say "downloaded ($hash)"
    return 0
  fi
  rm -f "$HASH_FILE"
  if [ ! -f "$OUT/sources.json" ]; then
    tag="$(newest_tag)" || true
    if [ -n "$tag" ]; then
      say "bundle $hash is not published; looking for unchanged meshes in $tag"
      download "$tag" || true
      rm -f "$HASH_FILE"
    fi
  fi
  say "$(mesh_files prune "$OUT")"
  return 1
}

cmd_fetch() {
  local hash
  hash="$(mesh_files id)"
  get_bundle "$hash" && return 0
  # Often only the license texts are new. Then nothing is left to convert.
  if mesh_files finish "$OUT" 2> /dev/null; then
    echo "$hash" > "$HASH_FILE"
    return 0
  fi
  if [ -n "$(find "$OUT" -name '*.glb' -print -quit)" ]; then
    say "the viewer shows the source meshes for the rest ('$0 build' converts them)"
    return 0
  fi
  cmd_build
}

cmd_build() {
  local hash
  hash="$(mesh_files id)"
  rm -f "$HASH_FILE"
  mesh_files prune "$OUT" > /dev/null
  say "generating GLBs locally (this is slow)…"
  # Also when it is stopped or a mesh fails: the next build goes on from there.
  trap 'readable "$OUT"; mesh_files record "$OUT" > /dev/null' EXIT
  # Each run also writes manifest.json; "finish" writes the complete one.
  mesh_files packages \
    | xargs -P "${MESH_JOBS:-1}" -I{} python3 "$CONVERTER" --out "$OUT" --packages {}
  trap - EXIT
  readable "$OUT"
  mesh_files finish "$OUT"
  echo "$hash" > "$HASH_FILE"
}

cmd_download() {
  local hash
  hash="$(mesh_files id)"
  get_bundle "$hash"
}

# CI runs keep the meshes they convert as an artifact named meshes-<id>. Take only those
# of this repository's own branches: anyone can start a run from a fork.
cmd_reuse() {
  local hash url tmp
  hash="$(mesh_files id)"
  url="$(get "https://api.github.com/repos/$REPO_SLUG/actions/artifacts?name=meshes-$hash" \
    | python3 -c '
import json, sys
for a in json.load(sys.stdin)["artifacts"]:
    run = a["workflow_run"]
    if not a["expired"] and run["head_repository_id"] == run["repository_id"]:
        print(a["archive_download_url"])
        break')" || return 1
  [ -n "$url" ] || { say "no earlier run has converted bundle $hash"; return 1; }
  tmp="$(mktemp -d)"
  if get -o "$tmp/artifact.zip" "$url" \
      && python3 -m zipfile -e "$tmp/artifact.zip" "$tmp" \
      && mkdir "$tmp/new" && tar -xzf "$tmp/meshes-opt.tar.gz" -C "$tmp/new" \
      && readable "$tmp/new" && mesh_files finish "$tmp/new"; then
    rm -rf "$OUT"
    mv "$tmp/new" "$OUT"
    rm -rf "$tmp"
    echo "$hash" > "$HASH_FILE"
    say "reused the meshes of an earlier run ($hash)"
  else
    rm -rf "$tmp"
    return 1
  fi
}

cmd_pack() {
  readable "$OUT"
  mesh_files finish "$OUT"
  mesh_files id > "$HASH_FILE"
  # Archive the CONTENTS of meshes-opt/ (manifest.json, .bundle-hash, <pkg>/…)
  # so it extracts straight into a meshes-opt/ dir on the consumer side.
  tar -czf "$ARCHIVE" -C "$OUT" .
  say "packed $ARCHIVE ($(cat "$HASH_FILE"), $(du -h "$ARCHIVE" | cut -f1))"
}

case "${1:-}" in
  hash)  mesh_files id ;;
  fetch) cmd_fetch ;;
  build) cmd_build ;;
  download) cmd_download ;;
  reuse) cmd_reuse ;;
  pack)  cmd_pack ;;
  *) echo "usage: $0 {hash|fetch|download|build|reuse|pack}" >&2; exit 2 ;;
esac
