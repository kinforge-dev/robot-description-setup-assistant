"""rdsa.verify.dh_urdf: a written URDF against the DH table it came from (#437)."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def written(tmp_path_factory):
    sys.path.insert(0, str(ROOT / "tools"))
    import demo_robot
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source = tmp_path_factory.mktemp("source")
    work = tmp_path_factory.mktemp("work")
    demo_robot.write(source)
    zero = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}
    context = server.context_of(server.arguments(["--input", str(source), "--output",
                                                  str(work)]))
    built = server.call(context, TOOLS["build_robot"], {
        "project": "demo", "id": "demo", "deliver": {"urdf": "robot.urdf"},
        "components": [{"id": "demo_arm", "generator": "dh_table", "file": "arm/dh.csv",
                        "folder": "arm", "base": zero, "transform": zero}]})
    assert built.status == "ok", built.diagnostics
    return (work / "robot.urdf").read_text(), (source / "arm" / "dh.csv").read_text()


def _table(text, base=(0.0, 0.0, 0.0)):
    from rdsa.authoring.dh import read_csv
    from rdsa.contracts.spec import Transform

    table, found = read_csv(text)
    assert table is not None, found
    return table.model_copy(update={"base": Transform(translation_m=base, rpy_rad=(0, 0, 0))})


def test_the_written_urdf_matches_its_table(written):
    from rdsa.verify import dh_urdf

    urdf, csv = written
    report = dh_urdf.check(urdf, _table(csv), "demo_arm_", "arm/dh.csv")
    assert report.status == "pass", report.diagnostics
    assert "51 joint vectors: 0 differences" in report.summary
    assert "DH frame 0 at (0, 0, 0) m" in report.summary


def _turned(urdf: str, joint: str) -> str:
    start = urdf.index(f'<joint name="{joint}"')
    end = urdf.index("</joint>", start)
    flipped = re.sub(r'<axis xyz="([^"]*)"', lambda m: '<axis xyz="' + " ".join(
        str(-float(v)) for v in m.group(1).split()) + '"', urdf[start:end])
    return urdf[:start] + flipped + urdf[end:]


@pytest.mark.parametrize("change", ["axis", "offset", "base"])
def test_a_wrong_sign_offset_or_base_is_found(written, change):
    """Each agrees with the table at zero or in most poses, so the check moves the joints."""
    from rdsa.verify import dh_urdf

    urdf, csv = written
    table = _table(csv)
    if change == "axis":
        urdf = _turned(urdf, "demo_arm_j3")
    elif change == "offset":
        csv = csv.replace("j2,revolute,400,0,0,90", "j2,revolute,400,0,0,0")
        table = _table(csv)
    else:
        table = _table(csv, base=(0.0, 0.0, 0.05))
    report = dh_urdf.check(urdf, table, "demo_arm_", "arm/dh.csv")
    assert report.status == "fail", report.summary
    assert {d.code for d in report.diagnostics} == {"KINEMATIC_POSE_MISMATCH"}
    assert len(report.diagnostics) <= 10


def test_a_joint_the_urdf_lacks_fails(written):
    from rdsa.verify import dh_urdf

    urdf, csv = written
    report = dh_urdf.check(urdf, _table(csv), "other_", "arm/dh.csv")
    assert report.status == "fail"
    assert [d.code for d in report.diagnostics] == ["KINEMATIC_ENTITY_MISMATCH"]
