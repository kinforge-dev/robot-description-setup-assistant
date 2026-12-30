"""rdsa-mcp, or python3 -m rdsa.mcp: the MCP server over stdio."""
import sys


def run() -> int:
    try:
        from rdsa.mcp.server import main
    except ModuleNotFoundError as error:  # the web app's install has no MCP SDK
        if (error.name or "").split(".")[0] not in ("mcp", "mcp_types"):
            raise
        sys.stderr.write("rdsa-mcp needs the MCP SDK: pip install 'rdsa[mcp]', or "
                         "pip install -r rdsa/requirements-mcp.txt in a checkout\n")
        return 2
    return main()


if __name__ == "__main__":
    sys.exit(run())
