"""The inspect walkthrough of docs/getting-started.md, run as written (#332).

Each bash block after the "checked" marker runs in order, in a fresh HOME and folder, with `rdsa`
standing for `python -m rdsa.cli` of this checkout. The folder name has a space on purpose.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs/getting-started.md"
SAMPLE = ROOT / "examples/getting-started/inspect"


def blocks() -> list[str]:
    text = DOC.read_text(encoding="utf-8")
    checked = text[text.index("<!-- checked:"):text.index("**Agent.** Call the MCP tool")]
    return re.findall(r"```bash\n(.*?)```", checked, flags=re.S)


def digests() -> dict[str, str]:
    return {str(p.relative_to(SAMPLE)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(SAMPLE.rglob("*")) if p.is_file()}


@pytest.mark.skipif(sys.platform == "win32", reason="the walkthrough is for bash")
def test_inspect_walkthrough_runs_as_documented(tmp_path):
    found = blocks()
    assert len(found) == 2
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    (work / "examples").mkdir()
    (work / "examples/getting-started").symlink_to(ROOT / "examples/getting-started")
    before = digests()
    env = {**os.environ, "HOME": str(home), "PYTHONPATH": str(ROOT / "rdsa")}
    prelude = f'rdsa() {{ "{sys.executable}" -m rdsa.cli "$@"; }}\nset -e\n'
    outputs = []
    for block in found:
        done = subprocess.run(["bash", "-c", prelude + block], cwd=work, env=env,
                              capture_output=True, text=True, timeout=120, check=False)
        assert done.returncode == 0, done.stderr
        outputs.append(done.stdout.strip())
    assert outputs == ["exit 1", "exit 0"]
    first = json.loads((work / "before.json").read_text())
    assert [d["code"] for d in first["diagnostics"]] == ["MESH_MISSING"]
    assert "collision mesh of link:link1 does not exist" in first["summary"]
    second = json.loads((work / "after.json").read_text())
    assert second["summary"] == "two_link.urdf: pass"
    assert {"xacro expansion", "launch files", "build and install"} <= set(
        second["result"]["not_tested"])
    # The copy was fixed; the sample in the repository was not touched.
    assert digests() == before
    copy = home / "robots/my arm/two_link/two_link.urdf"
    assert "meshes/link1.stl" in copy.read_text().split("<collision>")[2]
