"""One draft handed from an agent to the offline Designer and back, across three interfaces
(#476 step 3).

1. The agent's project (this file, with a fixed clock so the files can be committed): the
   two-link arm at revision 2, exported as a ZIP; then the agent deletes the TCP frame, which
   makes revision 3, exported too. Both go to frontend/src/__tests__/handoffCases.json.
2. The engineer, in the Designer page (frontend/src/__tests__/DesignerHandoff.test.tsx): opens
   revision 2, moves the TCP and exports a change; then opens revision 3, where the frame they
   moved is gone, keeps their frame over the deletion and exports a second change. The page
   writes both change files and the definition it ended with (handoffChange.json).
3. The agent again, over a real MCP stdio client in a new server process: the change made on
   revision 2 is refused as stale and writes nothing; the change made on revision 3 applies.
   The finalized arm has the identity RDSA's Python gives the Designer's definition, and
   resolve_assembly places the TCP where the engineer typed it.

    RDSA_WRITE_CASES=1 python -m pytest test/test_conformance_handoff.py   # step 1's file
    cd frontend && RDSA_WRITE_CASES=1 npx vitest run DesignerHandoff        # step 2's file
"""
from __future__ import annotations

import base64
import json
import math
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from local_fixtures import stl
from rdsa.authoring import drafts
from rdsa.contracts import definition as D
from rdsa.project.archive import export_archive
from rdsa.project.store import ProjectStore
from rdsa.workspace.roots import Workspace

ROOT = Path(__file__).resolve().parents[2]
CATALOG = Path(__file__).with_name("fixtures") / "conformance" / "catalog.yaml"
CASES = ROOT / "frontend" / "src" / "__tests__" / "handoffCases.json"
CHANGE = ROOT / "frontend" / "src" / "__tests__" / "handoffChange.json"
C = "two_link_arm"
TCP = f"{C}/frames/tool"
# Where the engineer puts the TCP on link1, in the Designer's inspector: 0.25 m out, 0.01 m
# aside and 0.04 m up, turned 90 degrees about y. link1 is 0.1 m above the mount.
TYPED = {"translation_m": [0.25, 0.01, 0.04], "rpy_rad": [0, math.pi / 2, 0]}
WORLD = [0.25, 0.01, 0.14]


def clock() -> datetime:
    return datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)


def arm() -> dict:
    """The two-link arm of #292 with its mesh unit given: complete for the urdf profile."""
    data = yaml.safe_load((ROOT / "schemas/examples/robot-definition/two_link_arm.yaml"
                           ).read_text())
    link1 = next(link for link in data["links"] if link["id"] == "link1")
    link1["geometry"][0]["mesh"]["unit"] = "mm"
    return data


def folders(root: Path) -> tuple[Path, Path]:
    inputs, outputs = root / "in", root / "out"
    (inputs / "arm" / "meshes").mkdir(parents=True)
    (inputs / "arm" / "meshes" / "base.stl").write_bytes(stl(100, 100, 100))
    (inputs / "arm" / "meshes" / "link1.stl").write_bytes(stl(200, 40, 40))
    outputs.mkdir()
    return inputs, outputs


def agents_project(inputs: Path, outputs: Path, archives: bool = False) -> dict:
    """Revision 2 (the arm) and revision 3 (its TCP deleted), as the agent made them."""
    store = ProjectStore(Workspace(inputs, outputs), clock=clock)
    store.create("cell", "cell", "Cell", message="new draft")
    drafts.edit(store, "cell", 1, [drafts.Edit(op="create", path=C, value=arm())])
    found: dict = {}
    if archives:
        export_archive(store, "cell", "cell-r2.zip")
        found["r2"] = (outputs / "cell-r2.zip").read_bytes()
    drafts.edit(store, "cell", 2, [drafts.Edit(op="remove", path=TCP)])
    if archives:
        export_archive(store, "cell", "cell-r3.zip")
        found["r3"] = (outputs / "cell-r3.zip").read_bytes()
    return found


def test_the_agents_two_revisions_are_the_ones_the_designer_opens(tmp_path):
    inputs, outputs = folders(tmp_path)
    found = agents_project(inputs, outputs, archives=True)
    case = {"written_by": "rdsa/test/test_conformance_handoff.py", "project_id": "cell",
            "component": C, "frame": "tool", "typed": TYPED,
            "revision": 2, "archive_base64": base64.b64encode(found["r2"]).decode(),
            "newer_revision": 3, "newer_base64": base64.b64encode(found["r3"]).decode()}
    text = json.dumps(case, indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES") == "1":
        CASES.write_text(text, encoding="utf-8")
    assert CASES.read_text(encoding="utf-8") == text, (
        "run RDSA_WRITE_CASES=1 python -m pytest test/test_conformance_handoff.py")


def designer() -> dict:
    if not CHANGE.exists():
        pytest.skip("run the frontend test DesignerHandoff.test.tsx with RDSA_WRITE_CASES=1")
    return json.loads(CHANGE.read_text(encoding="utf-8"))


def test_the_designers_changes_are_revision_checked_edit_draft_requests():
    page = designer()
    stale, kept = page["stale_change"], page["change"]
    assert (stale["expected_revision"], kept["expected_revision"]) == (2, 3)
    assert stale["project_id"] == kept["project_id"] == "cell"
    assert [e["path"] for e in stale["edits"]] == [f"{TCP}/transform", f"{C}/provenance"]
    # On revision 3 the frame is gone, so keeping it puts the whole frame back.
    added = [e for e in kept["edits"] if (e["op"], e["path"]) == ("add", f"{C}/frames")]
    assert len(added) == 1, kept["edits"]
    frame = added[0]["value"]
    assert frame["id"] == "tool" and frame["link"] == "link1"
    assert frame["transform"]["translation_m"] == pytest.approx(TYPED["translation_m"])
    assert frame["transform"]["rpy_rad"] == pytest.approx(TYPED["rpy_rad"])


def _mcp(inputs: Path, outputs: Path, calls):
    import anyio
    from conftest import with_path
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    here = ROOT / "rdsa"

    async def main():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "rdsa.mcp", "--catalog-file", str(CATALOG),
                                          "--input", str(inputs), "--output", str(outputs)],
            cwd=str(here), env=with_path(here))
        async with Client(params) as session:
            async def call(tool, arguments):
                return (await session.call_tool(tool, arguments)).structured_content
            return await calls(call)
    return anyio.run(main)


def tree(path: Path) -> dict[str, bytes]:
    return {p.relative_to(path).as_posix(): p.read_bytes()
            for p in sorted(path.rglob("*")) if p.is_file()}


def test_the_designers_change_goes_back_through_mcp_with_identity_and_poses(tmp_path):
    pytest.importorskip("mcp")
    page = designer()
    inputs, outputs = folders(tmp_path)
    agents_project(inputs, outputs)
    (inputs / "stale.json").write_text(json.dumps(page["stale_change"]))
    (inputs / "change.json").write_text(json.dumps(page["change"]))
    project = outputs / "cell"

    async def calls(call):
        got = {"before": tree(project)}
        got["stale"] = await call("apply_draft_change", {"project": "cell", "file": "stale.json"})
        got["after_stale"] = tree(project)
        got["opened"] = await call("open_draft", {"project": "cell"})
        got["applied"] = await call("apply_draft_change", {"project": "cell",
                                                           "file": "change.json"})
        got["final"] = await call("finalize_draft", {
            "project": "cell", "component": C, "folder": "arm",
            "expected_revision": got["applied"]["result"]["revision"]})
        got["resolved"] = await call("resolve_assembly", {"spec": {"id": "cell", "instances": [
            {"id": "arm", "source": {"kind": "local", "handle": got["final"]["result"]["handle"]},
             "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}}]}})
        return got

    got = _mcp(inputs, outputs, calls)
    # The failed choice: the change on the older revision is refused and writes nothing; the
    # engineer's file stays where it was, to be made again on the newer revision.
    assert got["stale"]["status"] == "blocked", got["stale"]
    assert got["stale"]["diagnostics"][0]["code"] == "PROJECT_REVISION_CONFLICT"
    assert got["after_stale"] == got["before"]
    assert got["opened"]["result"]["revision"] == 3
    assert (inputs / "stale.json").exists()
    # The change on revision 3 applies, once.
    assert got["applied"]["status"] == "ok", got["applied"]
    assert got["applied"]["result"]["revision"] == 4
    assert got["final"]["status"] == "ok", got["final"]
    # The component is the one the Designer ended with: the same identity, by RDSA's Python.
    ended, found = D.validate(page["definition"])
    assert ended is not None, found
    assert got["final"]["result"]["identity"] == D.identity(ended)
    # And the poses: the TCP is where the engineer typed it, the flange where it was.
    frames = {f["name"]: f for f in got["resolved"]["result"]["frames"]}
    assert frames["arm.tcp"]["xyz_m"] == pytest.approx(WORLD)
    assert frames["arm.tcp"]["rpy_rad"] == pytest.approx([0, math.pi / 2, 0])
    assert frames["arm.flange"]["xyz_m"] == pytest.approx([0.2, 0, 0.1])


def test_the_python_client_applies_the_same_change_to_the_same_identity(tmp_path):
    """The same file through the Python API: the same revision and the same identity."""
    from rdsa.api import Client

    page = designer()
    inputs, outputs = folders(tmp_path)
    agents_project(inputs, outputs)
    (inputs / "change.json").write_text(json.dumps(page["change"]))
    with Client([CATALOG], inputs, outputs) as client:
        applied = client.call("apply_draft_change", {"project": "cell", "file": "change.json"})
        assert applied.status == "ok", applied.diagnostics
        final = client.call("finalize_draft", {"project": "cell", "component": C,
                                               "folder": "arm", "expected_revision": 4})
    ended, _ = D.validate(page["definition"])
    assert final.result.identity == D.identity(ended)
    shutil.rmtree(tmp_path)
