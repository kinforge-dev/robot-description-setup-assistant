"""python3 -m rdsa.mcp: the MCP server over stdio."""
import sys

try:
    from rdsa.mcp.server import main
except ModuleNotFoundError as error:  # the web app's install has no MCP SDK
    if (error.name or "").split(".")[0] not in ("mcp", "mcp_types"):
        raise
    sys.stderr.write("rdsa-mcp needs the MCP SDK: pip install -r rdsa/requirements-mcp.txt\n")
    sys.exit(2)

sys.exit(main())
