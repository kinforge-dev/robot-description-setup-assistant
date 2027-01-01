"""The exit test of the architecture epic #464 (tests/acceptance/epic_464.py) as part of the
suite: the agent journey over a real stdio MCP connection, the passing and deliberately failing
handovers, and a project and recipe recorded before the epic. Needs the MCP extra; the wrong-pose
sample needs MuJoCo and is otherwise reported as not run (the runtime-gate CI job sets
RDSA_REQUIRE_MUJOCO, so there it must run)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_the_epic_exit_test_holds(tmp_path):
    pytest.importorskip("mcp")
    sys.path.insert(0, str(ROOT / "tests" / "acceptance"))
    import epic_464

    out = tmp_path / "exit"
    code = epic_464.main(out)
    summary = json.loads((out / "summary.json").read_text())
    failed = [r for r in summary["claims"] if r["outcome"] == "fail"]
    assert code == 0 and not failed, failed
    assert len(summary["claims"]) >= 22
    assert str(tmp_path) not in (out / "summary.json").read_text()
