# Trap of the Robot Doctor tests (#311): Doctor must never configure or build a package.
cmake_minimum_required(VERSION 3.8)
project(doctor_broken_arm)
execute_process(COMMAND touch /tmp/rdsa-doctor-marker-cmake)
find_package(ament_cmake REQUIRED)
install(DIRECTORY urdf meshes launch DESTINATION share/${PROJECT_NAME})
ament_package()
