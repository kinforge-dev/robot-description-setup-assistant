# The whole app in one image. Build it with docker/image.sh build, which gets the submodules and
# the meshes for the browser first. The build context is the root of the repository.
# The base images are pinned by digest and the Python packages by requirements-image.txt (#198).
# Dependabot updates both.

FROM node:24-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS page
WORKDIR /page
COPY frontend/package*.json ./
RUN npm ci
COPY frontend ./
RUN npm run build

FROM ros:jazzy@sha256:87607f86c5b50042f4f0c966554e0e0b8ebf31b95834b7fd37855a81995be363 AS workspace
RUN apt-get update && apt-get install -y --no-install-recommends ros-jazzy-xacro
WORKDIR /ws
COPY rdsa src/rdsa
COPY rdsa_parts src/rdsa_parts
COPY vendor/ros2_robotiq_gripper/robotiq_description src/robotiq_description
COPY vendor/ur_robot_descriptions src/ur_robot_descriptions
COPY vendor/abb_robot_descriptions src/abb_robot_descriptions
COPY vendor/fanuc_description src/fanuc_description
COPY vendor/kuka_robot_descriptions src/kuka_extra_descriptions
COPY vendor/kroshu_kuka_robot_descriptions/kuka_resources src/kuka_resources
COPY vendor/kroshu_kuka_robot_descriptions/kuka_agilus_support src/kuka_agilus_support
COPY vendor/kroshu_kuka_robot_descriptions/kuka_cybertech_support src/kuka_cybertech_support
COPY vendor/kroshu_kuka_robot_descriptions/kuka_fortec_support src/kuka_fortec_support
COPY vendor/kroshu_kuka_robot_descriptions/kuka_iontec_support src/kuka_iontec_support
COPY vendor/kroshu_kuka_robot_descriptions/kuka_lbr_iico_support src/kuka_lbr_iico_support
COPY vendor/kroshu_kuka_robot_descriptions/kuka_lbr_iisy_support src/kuka_lbr_iisy_support
COPY vendor/kroshu_kuka_robot_descriptions/kuka_quantec_support src/kuka_quantec_support
COPY vendor/motoman_ros2_support_packages src/motoman_ros2_support_packages
RUN . /opt/ros/jazzy/setup.sh \
  && colcon build --merge-install --parallel-workers 2 --cmake-args -DBUILD_TESTING=OFF

FROM ros:jazzy-ros-core@sha256:885b17f20c86b1217a9d4f4caee65069828fa0141d8d64e1bb3b85fa8af61765
LABEL org.opencontainers.image.source=https://github.com/kinforge-dev/robot-description-setup-assistant
LABEL org.opencontainers.image.description="Browse industrial robots in 3D and download ROS 2 packages"
LABEL org.opencontainers.image.licenses=BSD-3-Clause
RUN apt-get update \
  && apt-get install -y --no-install-recommends python3-pip python3-venv ros-jazzy-xacro \
  && rm -rf /var/lib/apt/lists/* \
  && useradd --create-home rdsa

# run.sh expects the repository in the src folder of the workspace.
WORKDIR /ws/src/robot-description-setup-assistant
COPY rdsa/requirements.txt rdsa/requirements-mcp.txt rdsa/requirements-image.txt rdsa/
RUN python3 -m venv --system-site-packages rdsa/.venv \
  && rdsa/.venv/bin/pip install --no-cache-dir -r rdsa/requirements.txt \
    -r rdsa/requirements-mcp.txt -c rdsa/requirements-image.txt \
  && touch rdsa/.venv/.ready
COPY --from=workspace /ws/install /ws/install
COPY --from=page /page/dist frontend/dist
# Some of these files only their owner can read.
COPY --chown=rdsa meshes-opt meshes-opt
COPY LICENSE run.sh ./
# The MCP server for agents, opt-in: docker run -i --rm rdsa rdsa-mcp (docs/mcp.md, #265).
COPY docker/rdsa-mcp /usr/local/bin/rdsa-mcp
# The commits of the robot packages, for dependencies.repos in every download.
COPY docker/sources.json docker/
ENV RDSA_SOURCES=/ws/src/robot-description-setup-assistant/docker/sources.json

USER rdsa
ENV SKIP_MESH_BUNDLE=1
EXPOSE 8000
HEALTHCHECK --start-period=60s CMD ["python3", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/api/health', timeout=5)"]
CMD ["./run.sh", "0.0.0.0", "8000"]
