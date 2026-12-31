"""Temporary workspace roots of one MCP session (#457): bounded, removed at shutdown, and never
advertised as the user's input folder."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from rdsa.api import Client
from test_drafts import CATALOG, folders  # noqa: F401  (fixture)


def scratch(parent: Path) -> list[str]:
    return sorted(p.name for p in parent.iterdir() if p.name.startswith("rdsa-mcp-"))


def test_an_input_only_client_keeps_one_scratch_folder_and_removes_it(folders, tmp_path,  # noqa: F811
                                                                      monkeypatch):
    parent = tmp_path / "tmp"
    parent.mkdir()
    monkeypatch.setenv("TMPDIR", str(parent))
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", None)
    c = Client([CATALOG], folders[0], None)
    for _ in range(3):
        assert c.call("inspect_geometry", {"folder": "arm"}).status == "ok"
    assert c.call("inspect_geometry", {"folder": "nowhere"}).status != "ok"  # a failed call
    assert len(scratch(parent)) == 1
    c.close()
    assert scratch(parent) == []
    assert (folders[0] / "arm" / "meshes" / "base.stl").is_file()  # the caller's folder stays


def test_an_output_only_client_never_gets_an_input_folder(folders):  # noqa: F811
    with Client([CATALOG], None, folders[1]) as c:
        def refused():
            answer = c.call("inspect_geometry", {"folder": "."})
            return answer.status != "ok" and answer.diagnostics[0].code == "WORKSPACE_NO_INPUT"
        assert c.get_capabilities().result.workspace.inputs is None and refused()
        assert c.call("create_draft", {"project": "cell", "id": "cell"}).status == "ok"
        assert c.get_capabilities().result.workspace.inputs is None and refused()
        assert c.context.inputs is None
        assert (folders[1] / "cell").is_dir() or any(folders[1].iterdir())
    assert any(folders[1].iterdir())  # close() keeps the output folder and the draft


def test_independent_sessions_have_their_own_scratch(folders):  # noqa: F811
    a, b = Client([CATALOG], folders[0], None), Client([CATALOG], folders[0], None)
    a.call("inspect_geometry", {"folder": "arm"})
    b.call("inspect_geometry", {"folder": "arm"})
    assert a.context._scratch["scratch"] != b.context._scratch["scratch"]
    a.close()
    assert not a.context._scratch and b.context._scratch["scratch"].is_dir()
    b.close()


def test_a_stdio_server_leaves_no_scratch_after_a_clean_exit(folders, tmp_path):  # noqa: F811
    pytest.importorskip("mcp")
    import anyio
    from conftest import with_path
    from mcp import Client as McpClient
    from mcp.client.stdio import StdioServerParameters

    root = Path(__file__).resolve().parents[1]
    parent = tmp_path / "tmp"
    parent.mkdir()
    env = {**with_path(root), "TMPDIR": str(parent)}

    async def main():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "rdsa.mcp", "--catalog-file", str(CATALOG),
                                          "--input", str(folders[0])], cwd=str(root), env=env)
        async with McpClient(params) as session:
            for _ in range(3):
                answer = await session.call_tool("inspect_geometry", {"folder": "arm"})
                assert answer.structured_content["status"] == "ok"
            return scratch(parent)

    during = anyio.run(main)
    assert len(during) == 1
    assert scratch(parent) == []
