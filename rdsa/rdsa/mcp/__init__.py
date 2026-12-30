"""RDSA as a local MCP server for coding agents (#240).

``rdsa.mcp.tools`` defines the tools: their typed inputs and outputs and what they do, by calling
rdsa.service. It needs no MCP SDK, so tests and the CLI can call the same tools. ``rdsa.mcp.server``
puts them on the MCP SDK over stdio: ``rdsa-mcp`` or ``python3 -m rdsa.mcp``. docs/mcp.md explains
how to start it and what each tool answers.
"""
