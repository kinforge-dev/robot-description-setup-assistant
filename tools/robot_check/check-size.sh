#!/usr/bin/env bash
# Fail when the committed files would make the repository too large to clone.
#
#   check-size.sh <total MB> [<MB per file>]
#
# Sizes are as stored in git (meshes gzipped); identical files count once.
# git keeps every version of a mesh forever, so simplify it before committing.
set -euo pipefail

git ls-tree -r -l HEAD | sort -u -k3,3 | awk -v total="$1" -v each="${2:-5}" '
  { sum += $4 }
  $4 > each * 1e6 { printf "%s is %.1f MB, limit %s MB\n", $5, $4 / 1e6, each; bad = 1 }
  END {
    printf "Committed files: %.1f MB, limit %s MB\n", sum / 1e6, total
    exit bad || sum > total * 1e6
  }'
