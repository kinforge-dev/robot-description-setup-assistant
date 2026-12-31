"""Robot authoring: build and check RobotDefinitions (#286).

- ``frames``: transforms, forward kinematics of a definition, placing geometry given in assembly
  coordinates, and checks against reference poses (#295).
- ``dh``: kinematic chains from standard or modified (Craig) DH tables (#295).

These read and write rdsa.contracts.definition only: no ROS, no MCP SDK, no web server.
"""
