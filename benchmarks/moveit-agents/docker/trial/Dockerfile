# Trial image of the MoveIt-grade agent benchmark (#556); built by `python3 -m mvbench images`.
# The same base for every arm: ROS 2 Jazzy, MoveIt 2, ros2_control, Python with numpy, scipy
# and trimesh, the agent's binary. Arms B and C add the rdsa wheel and its documentation.
# The build context holds only this file, the agent binary, wheels/ and docs/.
FROM moveit/moveit2:jazzy-release
ARG ARM=A
RUN apt-get update && apt-get install -y --no-install-recommends \
      ros-jazzy-ros2-control ros-jazzy-ros2-controllers ros-jazzy-joint-state-publisher \
      ros-jazzy-joint-state-publisher-gui ros-jazzy-xacro liburdfdom-tools \
      python3-pip python3-numpy python3-scipy python3-yaml python3-colcon-common-extensions \
      xvfb git less ripgrep \
 && rm -rf /var/lib/apt/lists/* \
 && pip3 install --break-system-packages --no-cache-dir trimesh==4.5.3 pycollada==0.9.3
COPY claude /usr/local/bin/claude
COPY wheels/ /tmp/wheels/
COPY docs/ /tmp/docs/
RUN if [ "$ARM" != "A" ]; then \
      pip3 install --break-system-packages --no-cache-dir "$(ls /tmp/wheels/rdsa-*.whl)[mcp]" \
      && mkdir -p /opt/rdsa && cp -r /tmp/docs /opt/rdsa/docs; \
    fi \
 && rm -rf /tmp/wheels /tmp/docs \
 && mkdir -p /home/agent && chmod 777 /home/agent \
 && echo "source /opt/ros/jazzy/setup.bash" >> /etc/bash.bashrc
ENV ARM=$ARM
SHELL ["/bin/bash", "-c"]
ENTRYPOINT ["/bin/bash", "-c", "source /opt/ros/jazzy/setup.bash && exec \"$@\"", "--"]
