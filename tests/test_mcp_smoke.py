"""tests/mcp_smoke.py against rdsa-mcp of this checkout, without ROS (#265)."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = [
    pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="needs the MCP SDK"),
    pytest.mark.skipif(importlib.util.find_spec("ament_index_python") is not None,
                       reason="ROS is sourced: the catalog would be found"),
]


def test_the_smoke_client_passes_and_writes_a_redacted_transcript(tmp_path):
    transcript = tmp_path / "calls.jsonl"
    done = subprocess.run(
        [sys.executable, str(ROOT / "tests/mcp_smoke.py"), "--ros-free", "--transcript",
         str(transcript), "--", "env", f"PYTHONPATH={ROOT / 'rdsa'}", sys.executable, "-m",
         "rdsa.mcp", "--input", "{input}", "--output", "{output}"],
        capture_output=True, text=True, timeout=120, check=False, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert "all checks passed" in done.stderr
    text = transcript.read_text()
    assert "<input>" in text and "rdsa mcp smoke" not in text
    calls = [line.split('"', 4)[3] for line in text.splitlines()]
    assert calls[:3] == ["initialize", "tools/list", "get_capabilities"]


def test_a_failing_server_is_reported(tmp_path):
    done = subprocess.run(
        [sys.executable, str(ROOT / "tests/mcp_smoke.py"), "--ros-free", "--", "env",
         f"PYTHONPATH={ROOT / 'rdsa'}", sys.executable, "-m", "rdsa.mcp",
         "--catalog-file", "/nonexistent.yaml"],  # and no --input: inspection fails
        capture_output=True, text=True, timeout=120, check=False, cwd=tmp_path)
    assert done.returncode == 1, done.stderr
    assert "FAIL a plain URDF with relative meshes passes" in done.stderr
