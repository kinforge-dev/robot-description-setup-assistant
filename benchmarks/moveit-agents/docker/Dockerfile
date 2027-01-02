# Evaluator image for the MoveIt-grade agent benchmark (#550).
# Build: docker build -t mvbench-eval:local benchmarks/moveit-agents/docker
# The evaluator runs it with --network none; the submission is mounted read-only.
FROM moveit/moveit2:jazzy-release
RUN apt-get update && apt-get install -y --no-install-recommends \
      ros-jazzy-ur-description ros-jazzy-robotiq-description \
      xvfb imagemagick liburdfdom-tools python3-scipy python3-yaml \
 && rm -rf /var/lib/apt/lists/*
