#!/usr/bin/env bash
# Fail if a submodule commit is on no branch or tag of its repository. Such a commit
# may vanish, as when its branch is deleted, and then nobody can clone this repo.
set -euo pipefail
cd "$(dirname "$0")/.."

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
bad=0
while read -r key path; do
  url="$(git config -f .gitmodules "${key%.path}.url")"
  commit="$(git ls-tree HEAD "$path" | awk '{print $3}')"
  # Commits only, without the files.
  git clone -q --bare --filter=tree:0 "$url" "$work/repo"
  where="$(git -C "$work/repo" for-each-ref --contains "$commit" --format='%(refname:short)' \
    refs/heads refs/tags 2>/dev/null | paste -sd ' ' || true)"
  rm -rf "$work/repo"
  if [ -n "$where" ]; then
    echo "ok: $path ${commit:0:7} is on: $where"
  else
    echo "FAILED: $path ${commit:0:7} is on no branch or tag of $url" >&2
    bad=1
  fi
done < <(git config -f .gitmodules --get-regexp '\.path$')
exit "$bad"
