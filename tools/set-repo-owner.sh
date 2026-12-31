#!/usr/bin/env bash
# Point every link to this repository and its website at a new GitHub owner (#388).
#
#   tools/set-repo-owner.sh <new-owner>
#
# The current owner is the one in frontend/src/site.ts. Links that keep the first owner,
# sshaizkhan, on purpose (the released image, the CHANGELOG, the schema $ids) are left alone.
# tests/test_repo_owner.py fails while any link names another owner.
set -euo pipefail
cd "$(dirname "$0")/.."

new="${1:?usage: tools/set-repo-owner.sh <new-owner>}"
old="$(sed -n 's|.*https://github.com/\([^/]*\)/robot-description-setup-assistant.*|\1|p' frontend/src/site.ts | head -n 1)"
[[ -n "$old" ]] || { echo "no owner found in frontend/src/site.ts" >&2; exit 1; }
[[ "$old" != "$new" ]] || { echo "the owner is already $new"; exit 0; }

git grep -lzw -e "$old" -- ':!CHANGELOG.md' | xargs -0 -r \
  sed -i "/robot-description-setup-assistant/ s/\b$old\b/$new/g"
echo "changed $old to $new in $(git diff --name-only | wc -l) files"
