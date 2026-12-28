#!/usr/bin/env bash
# Fail if git holds a .dae mesh that is not gzip-compressed, as when someone commits
# without having run scripts/setup-git-filters.sh.
set -euo pipefail

bad=0
while read -r _ hash _ path; do
  if [ "$(git cat-file blob "$hash" 2>/dev/null | head -c 2 | od -An -tx1)" != " 1f 8b" ]; then
    echo "not compressed: $path" >&2
    bad=$((bad + 1))
  fi
done < <(git ls-files -s -- '*.dae')
if [ "$bad" -gt 0 ]; then
  echo "Run scripts/setup-git-filters.sh, then: git add --renormalize ." >&2
  exit 1
fi
echo "All .dae meshes are compressed."
