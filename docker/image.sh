#!/usr/bin/env bash
# Build and test the Docker image of the app.
#
#   docker/image.sh build [name]   build it (default name: rdsa)
#   docker/image.sh test [name]    start it, check every catalog entry, stop it
#   docker/image.sh site OUT [--only ID...]
#                                  write the website with the image rdsa to the new folder
#                                  OUT. Needs Node.js. --only takes just these models
#
# The test needs python3 with PyYAML. With BROWSER_PYTHON set to a python that has
# Playwright, it also uses the app in a browser. With MCP_PYTHON set to a python that has the
# MCP SDK, it also uses rdsa-mcp in the image as a user, writing to a mounted folder
# (MCP_TRANSCRIPT: where to keep the calls). With REQUIRE_BUNDLE=1, as for a release,
# the build fails without the whole mesh bundle, and the test checks that the image has it.
set -euo pipefail
cd "$(dirname "$0")/.."
name="${2:-rdsa}"

complete_bundle() {
  [ -f meshes-opt/.bundle-hash ] \
    && [ "$(cat meshes-opt/.bundle-hash)" = "$(bash tools/mesh-bundle.sh hash)" ]
}

case "${1:-}" in
  build)
    ./bootstrap.sh
    # Without the exact bundle, the viewer shows the source meshes for the rest.
    if ! bash tools/mesh-bundle.sh download; then
      if [ "${REQUIRE_BUNDLE:-0}" = 1 ]; then
        echo "ERROR: the mesh bundle could not be downloaded" >&2
        exit 1
      fi
      mkdir -p meshes-opt
    fi
    PYTHONPATH=rdsa python3 -m rdsa.sources vendor rdsa_parts > docker/sources.json
    docker build -t "$name" -f docker/Dockerfile .
    ;;
  test)
    options=()
    if complete_bundle; then
      options=(--bundle)
    elif [ "${REQUIRE_BUNDLE:-0}" = 1 ]; then
      echo "ERROR: meshes-opt/ is not the whole mesh bundle of this checkout" >&2
      exit 1
    fi
    container="$(docker run --rm -d -p 127.0.0.1:8000:8000 "$name")"
    trap 'docker logs "$container" 2>&1 | tail -n 50; docker stop "$container" > /dev/null' EXIT
    python3 tests/smoke_test.py http://127.0.0.1:8000 --wait 90 "${options[@]}"
    # A start without false alarms (#182).
    if docker logs "$container" 2>&1 | grep -E "could not check|ERROR"; then
      echo "ERROR: the image warns on start" >&2
      exit 1
    fi
    if [ -n "${BROWSER_PYTHON:-}" ]; then
      "$BROWSER_PYTHON" tests/browser_check.py http://127.0.0.1:8000 "${options[@]}"
    fi
    if [ -n "${MCP_PYTHON:-}" ]; then
      transcript=()
      [ -n "${MCP_TRANSCRIPT:-}" ] && transcript=(--transcript "$MCP_TRANSCRIPT")
      "$MCP_PYTHON" tests/mcp_smoke.py --catalog "${transcript[@]}" -- \
        docker run -i --rm --network none --user "$(id -u):$(id -g)" \
        -v "{input}:/in:ro" -v "{output}:/out" "$name" rdsa-mcp --input /in --output /out
    fi
    ;;
  site)
    out="${2:?the new folder for the website}"
    shift 2
    complete_bundle || { echo "ERROR: the website needs all meshes in meshes-opt/" >&2; exit 1; }
    (cd frontend && npm ci && npm run build:hosted)
    mkdir -p "$out"
    # As the user of this folder, so that the files belong to them.
    docker run --rm --user "$(id -u):$(id -g)" -e PYTHONDONTWRITEBYTECODE=1 \
      -v "$(cd "$out" && pwd):/site" -v "$PWD/frontend/dist-hosted:/page:ro" rdsa \
      bash -c '. /ws/install/setup.bash && exec rdsa/.venv/bin/python -m rdsa.hosted /site \
        --page /page --meshes meshes-opt "$@"' site "$@"
    ;;
  *) echo "usage: $0 {build|test} [name] | site OUT [--only ID...]" >&2; exit 2 ;;
esac
