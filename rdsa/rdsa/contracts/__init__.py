"""Versioned contracts shared by the Python service, the web API, MCP, the CLI and CI (#225).

- ``spec``: AssemblySpec, what a user asks for, and the adapter from ``assembly.json`` v1 (#234).
- ``definition``: RobotDefinition, the editable source of one component (#292).
- ``diagnostics``: one shape for every problem, and the status of a check (#236).

These modules need only the standard library and pydantic: no ROS, no MCP SDK.
"""
