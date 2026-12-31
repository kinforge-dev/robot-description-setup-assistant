"""The second first-time demo of #332 in process: the same steps as
tests/acceptance/repair_demo.py, which CI runs over stdio against an installed rdsa-mcp. A
missing collision mesh is repaired in a copy, and the originals keep their bytes."""
from __future__ import annotations

import sys
from pathlib import Path

import anyio
import local_fixtures
import pytest
from rdsa.api import Client

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "acceptance"))
import repair_demo as D  # noqa: E402


@pytest.fixture
def demo(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    original = local_fixtures.ARM.replace(D.GOOD, D.MOVED)
    local_fixtures.arm_package(inputs / "my_arm", original)
    outputs.mkdir()
    client = Client([ROOT / "rdsa_parts" / "catalog.yaml"], inputs, outputs)

    async def call(name, arguments):
        return client.call(name, arguments).model_dump(mode="json")

    return call, inputs, outputs, original


def test_the_copy_is_repaired_and_the_originals_keep_their_bytes(demo):
    call, inputs, outputs, original = demo
    before = D.digests(inputs)
    result = anyio.run(D.steps, call)
    assert result == {"edit": {"before": D.MOVED, "after": D.GOOD, "confidence": "unambiguous"},
                      "status": "repaired", "comparison": "pass", "removed": ["MESH_MISSING"]}
    assert D.digests(inputs) == before
    copy = (outputs / "my_arm_repaired" / "urdf" / "my_arm.urdf").read_text()
    assert copy == original.replace(D.MOVED, D.GOOD)


def test_a_mesh_that_only_shares_its_file_name_stops_the_demo(demo):
    call, inputs, _outputs, _original = demo
    urdf = inputs / "my_arm" / "urdf" / "my_arm.urdf"
    # Only the visual mesh has the name now: the plan asks instead of taking it (#158).
    (inputs / "my_arm" / "meshes" / "collision" / "link_2.stl").unlink()
    before = D.digests(inputs)
    with pytest.raises(SystemExit, match=r'"needs_input".*mappings\[package://my_arm/mesh/'):
        anyio.run(D.steps, call)
    assert D.digests(inputs) == before and urdf.exists()
