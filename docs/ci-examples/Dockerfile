# rdsa-ci in a container, for any CI or a laptop (#315). See docs/ci.md.
#
#   docker build -t rdsa-ci --build-arg RDSA_VERSION=master docs/ci-examples
#   docker run --rm --network none -v "$PWD:/repo:ro" -v "$PWD/rdsa-evidence:/evidence" \
#     rdsa-ci check --evidence /evidence
#
# --network none and a read-only repository: an untrusted contribution can reach nothing.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ARG RDSA_VERSION=master
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory '*' \
    && python3 -m venv /opt/rdsa \
    && /opt/rdsa/bin/pip install --no-cache-dir \
       "rdsa @ git+https://github.com/sshaizkhan/robot-description-setup-assistant@${RDSA_VERSION}#subdirectory=rdsa" \
       mujoco==4.2.0
WORKDIR /repo
ENTRYPOINT ["/opt/rdsa/bin/rdsa-ci", "--repo", "/repo"]
