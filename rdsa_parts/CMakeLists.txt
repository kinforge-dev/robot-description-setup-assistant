cmake_minimum_required(VERSION 3.8)
project(rdsa_parts)

find_package(ament_cmake REQUIRED)

install(FILES catalog.yaml DESTINATION share/${PROJECT_NAME})
install(DIRECTORY images urdf DESTINATION share/${PROJECT_NAME})

ament_package()
