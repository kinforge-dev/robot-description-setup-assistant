# What this project needs: ROS 2 with RViz, Python, Node.js and the test tools (#207).
FROM osrf/ros:jazzy-desktop

# Node.js for the web page, the same major version as CI and run.sh.
COPY --from=node:24-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:24-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
  && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y \
lsb-release \
net-tools \
iputils-ping \
apt-utils \
build-essential \
psmisc \
vim-gtk3 \
git \
wget \
sudo \
gnupg \
keyboard-configuration \
tigervnc-standalone-server \
tigervnc-common \
openbox \
x11-utils \
 && rm -rf /var/lib/apt/lists/*

ARG USERNAME=bot
ARG PASSWORD=""
ARG DISTRO=Linux

ENV USER_NAME=$USERNAME
ENV PASSWORD=$PASSWORD
ENV DISTRO=$DISTRO

# The image has a user with the id 1000, which $USER_NAME needs to own the mounted files.
RUN if id ubuntu > /dev/null 2>&1; then userdel --remove ubuntu; fi
RUN adduser --ingroup sudo --disabled-password --gecos "" --shell /bin/bash --home /home/$USER_NAME $USER_NAME
RUN echo '%sudo ALL=(ALL) NOPASSWD:ALL' >> /etc/sudoers
RUN if [ ! -z "$PASSWORD" ]; then echo $USER_NAME:$PASSWORD | chpasswd; fi
ENV HOME /home/$USER_NAME
USER $USER_NAME

RUN rosdep update
RUN sudo apt update

RUN sudo apt install -y python3-colcon-common-extensions
RUN sudo apt install -y python3-colcon-mixin
RUN sudo apt-get install -y mesa-utils
RUN sudo apt install -y python3-vcstool
RUN sudo apt-get install -y python3-pip

# Cyclone DDS
RUN sudo apt install -y ros-$ROS_DISTRO-rmw-cyclonedds-cpp
ENV RMW_IMPLEMENTATION=rmw_cyclonedds_cpp

# Install Bash completion
RUN sudo apt install -y bash-completion

# For the tests: tests/test_packages.sh and the robot check draw RViz on a virtual display.
RUN sudo apt install -y ros-$ROS_DISTRO-xacro python3-venv xvfb imagemagick liburdfdom-tools

RUN if [ "$DISTRO" = "WSL" ]; then \
        sudo apt-get update && sudo apt-get install -y vainfo && \
        echo "export LIBVA_DRIVER_NAME=d3d12" >> $HOME/.bashrc && \
        echo "export LD_LIBRARY_PATH=/usr/lib/wsl/lib" >> $HOME/.bashrc; \
    fi


# Pre-create the ROS workspace owned by the non-root user so bind-mounting only
# a sub-path (the macOS case) doesn't leave root-owned parents that block colcon
# from writing build/, install/, log/, colcon-log. Harmless on Linux (the full
# rds_ws mount overlays this).
RUN sudo mkdir -p /home/$USER_NAME/rds_ws/src \
    && sudo chown -R $USER_NAME:sudo /home/$USER_NAME/rds_ws


CMD [ "bash" ]
