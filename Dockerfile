# The whole app in one image. Build it with scripts/docker-image.sh build, which gets the
# submodules and the meshes for the browser first.

FROM node:20-slim AS page
WORKDIR /page
COPY deps/app-robot-description-setup-assistant/frontend/package*.json ./
RUN npm ci
COPY deps/app-robot-description-setup-assistant/frontend ./
RUN npm run build

FROM ros:humble AS workspace
RUN apt-get update && apt-get install -y --no-install-recommends ros-humble-yaml-cpp-vendor
WORKDIR /ws
COPY robot_catalog_core src/robot_catalog_core
COPY robot_catalog_msgs src/robot_catalog_msgs
COPY robot_catalog_server src/robot_catalog_server
COPY robot_description_setup_assistant src/robot_description_setup_assistant
COPY deps/ros2_robotiq_gripper/robotiq_description src/robotiq_description
COPY deps/ur_robot_descriptions src/ur_robot_descriptions
COPY deps/abb_robot_descriptions src/abb_robot_descriptions
COPY deps/fanuc_robot_descriptions src/fanuc_robot_descriptions
COPY deps/kuka_robot_descriptions src/kuka_robot_descriptions
COPY deps/yaskawa_robot_descriptions src/yaskawa_robot_descriptions
RUN . /opt/ros/humble/setup.sh \
  && colcon build --merge-install --parallel-workers 2 --cmake-args -DBUILD_TESTING=OFF

FROM ros:humble-ros-core
LABEL org.opencontainers.image.source=https://github.com/sshaizkhan/robot-description-setup-assistant
LABEL org.opencontainers.image.description="Browse industrial robots in 3D and download ROS 2 packages"
LABEL org.opencontainers.image.licenses=BSD-3-Clause
RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    python3-pip python3-venv ros-humble-xacro ros-humble-yaml-cpp-vendor \
  && rm -rf /var/lib/apt/lists/* \
  && useradd --create-home rdsa

# run.sh expects the repository in the src folder of the workspace.
ENV REPO=/ws/src/robot-description-setup-assistant
ENV APP=$REPO/deps/app-robot-description-setup-assistant
WORKDIR $REPO
COPY deps/app-robot-description-setup-assistant/backend $APP/backend
RUN python3 -m venv --system-site-packages "$APP/backend/.venv" \
  && "$APP/backend/.venv/bin/pip" install --no-cache-dir --upgrade pip setuptools wheel \
  && "$APP/backend/.venv/bin/pip" install --no-cache-dir -e "$APP/backend"
COPY --from=workspace /ws/install /ws/install
COPY --from=page /page/dist $APP/frontend/dist
# Some of these files only their owner can read.
COPY --chown=rdsa meshes-opt meshes-opt
COPY LICENSE run.sh ./

USER rdsa
ENV SKIP_MESH_BUNDLE=1
EXPOSE 8000
HEALTHCHECK --start-period=60s CMD ["python3", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/api/health', timeout=5)"]
CMD ["./run.sh", "0.0.0.0", "8000"]
