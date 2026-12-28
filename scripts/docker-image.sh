#!/usr/bin/env bash
# Build and test the Docker image of the app.
#
#   scripts/docker-image.sh build [name]   build it (default name: rdsa)
#   scripts/docker-image.sh test [name]    start it, check every catalog entry, stop it
#
# The test needs python3 with PyYAML. With BROWSER_PYTHON set to a python that has
# Playwright, it also uses the app in a browser.
set -euo pipefail
cd "$(dirname "$0")/.."
name="${2:-rdsa}"

complete_bundle() {
  [ -f meshes-opt/.bundle-hash ] \
    && [ "$(cat meshes-opt/.bundle-hash)" = "$(bash scripts/mesh-bundle.sh hash)" ]
}

case "${1:-}" in
  build)
    ./bootstrap.sh
    # Without the exact bundle, the viewer shows the source meshes for the rest.
    bash scripts/mesh-bundle.sh download || mkdir -p meshes-opt
    docker build -t "$name" .
    ;;
  test)
    options=()
    if complete_bundle; then options=(--bundle); fi
    container="$(docker run --rm -d -p 127.0.0.1:8000:8000 "$name")"
    trap 'docker logs "$container" 2>&1 | tail -n 50; docker stop "$container" > /dev/null' EXIT
    python3 scripts/smoke_test.py http://127.0.0.1:8000 --wait 90 "${options[@]}"
    if [ -n "${BROWSER_PYTHON:-}" ]; then
      "$BROWSER_PYTHON" scripts/browser_check.py http://127.0.0.1:8000 "${options[@]}"
    fi
    ;;
  *) echo "usage: $0 {build|test} [name]" >&2; exit 2 ;;
esac
