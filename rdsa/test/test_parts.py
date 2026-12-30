"""search_parts and describe_part (#241) on the catalog of rdsa_parts, without ROS: the service
and an MCP client give the same answers."""
from __future__ import annotations

import dataclasses
import json
import shutil
import sys
from pathlib import Path

import pytest
from conftest import with_path
from rdsa.assembly import Assembly, AssemblyError
from rdsa.catalog import Catalog, Filter
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.service import Service
from rdsa.service.parts import DescribeQuery, PartQuery

EXAMPLES = {"ur10", "ur10e", "crx10ia_l", "crx20ia_l"}  # 10 kg or more, 1300 mm or more

# A stand-in for xacro's output for the 2F-85 alone: a mimic, a zero lower limit, two meshes.
GRIPPER = """<robot name="robotiq_2f85">
  <link name="world"/>
  <link name="robotiq_85_base_link"><visual><geometry>
    <mesh filename="package://robotiq_description/meshes/visual/2f_85/base.dae"/></geometry>
  </visual></link>
  <link name="left_knuckle"><visual><geometry>
    <mesh filename="package://robotiq_description/meshes/visual/2f_85/knuckle.dae"/></geometry>
  </visual></link>
  <link name="right_knuckle"/>
  <link name="robotiq_2f85_tcp"/>
  <joint name="robotiq_2f85_base" type="fixed"><parent link="world"/>
    <child link="robotiq_85_base_link"/></joint>
  <joint name="finger_joint" type="revolute"><parent link="robotiq_85_base_link"/>
    <child link="left_knuckle"/><axis xyz="1 0 0"/>
    <limit lower="0" upper="0.8" effort="50" velocity="0.5"/></joint>
  <joint name="right_knuckle_joint" type="revolute"><parent link="robotiq_85_base_link"/>
    <child link="right_knuckle"/><axis xyz="-1 0 0"/>
    <limit lower="-0.8" upper="0" effort="50" velocity="0.5"/>
    <mimic joint="finger_joint" multiplier="-1" offset="0"/></joint>
  <joint name="robotiq_2f85_tcp_joint" type="fixed"><parent link="world"/>
    <child link="robotiq_2f85_tcp"/><origin xyz="0 0 0.149"/></joint>
</robot>"""


def expand(assembly: Assembly) -> str:
    if assembly.id == "robotiq_2f85":
        return GRIPPER
    raise AssemblyError(f"no URDF of {assembly.id} in these tests")


def no_xacro(_assembly: Assembly) -> str:
    raise FileNotFoundError("[Errno 2] No such file or directory: 'xacro'")


@dataclasses.dataclass
class FakeSource:
    repository: str = "https://github.com/PickNikRobotics/ros2_robotiq_gripper"
    commit: str = "0123456789abcdef0123456789abcdef01234567"
    changed: bool = False


@pytest.fixture
def service(parts_catalog) -> Service:
    return Service(parts_catalog, expand=expand, installed=lambda _package: None,
                   sources=lambda _package: FakeSource(), licenses=lambda _p: "BSD-3-Clause")


def ids(service: Service, **query) -> list[str]:
    """Every page."""
    found: list[str] = []
    wanted = PartQuery(page_size=100, **query)
    while True:
        result, _ = service.search_parts(wanted)
        found += [item.id for item in result.items]
        if not result.next_cursor:
            return found
        wanted = wanted.model_copy(update={"cursor": result.next_cursor})


def test_the_four_examples_and_the_workpiece_bound(service):
    found = set(ids(service, type="arm", min_rated_payload_kg=10, min_reach_mm=1300))
    assert EXAMPLES <= found
    heavier = set(ids(service, type="arm", min_rated_payload_kg=10.9, min_reach_mm=1300))
    assert EXAMPLES & heavier == {"ur10e", "crx20ia_l"}  # the two 10 kg arms drop out


def test_values_and_matches_are_reported(service):
    result, notes = service.search_parts(PartQuery(type="arm", text="UR10e",
                                                   min_rated_payload_kg=10))
    assert not notes
    item = result.items[0]
    assert (item.id, item.rated_payload_kg, item.reach_mm, item.mass_kg) == \
        ("ur10e", 12.5, 1300, 33.5)
    assert item.matched == {"type": "arm", "min_rated_payload_kg": 12.5}
    assert item.available is None  # cannot be told without ROS


def test_same_order_as_the_catalog_and_the_web_page(service, parts_catalog):
    wanted = Filter(type="arm", min_payload=10, min_reach=1300, sort_by="reach")
    expected = [p.id for p in parts_catalog.find(wanted)]
    assert ids(service, type="arm", min_rated_payload_kg=10, min_reach_mm=1300,
               sort="reach") == expected


@pytest.mark.parametrize("sort", ["catalog", "rated_payload", "reach"])
def test_pages_have_no_gaps_or_repeats(service, sort):
    query = PartQuery(type="arm", min_reach_mm=900, sort=sort, page_size=7)
    seen: list[str] = []
    total = None
    while True:
        result, _ = service.search_parts(query)
        total = result.total
        seen += [item.id for item in result.items]
        if not result.next_cursor:
            break
        query = query.model_copy(update={"cursor": result.next_cursor})
    assert len(seen) == len(set(seen)) == total
    assert seen == ids(service, type="arm", min_reach_mm=900, sort=sort)


def test_unknown_values_never_match_a_range(parts_catalog):
    part = parts_catalog.get("crx10ia_lp")  # its catalog entry has no mass
    assert part.specifications.weight_kg == 0
    blank = dataclasses.replace(part, id="mystery", specifications=dataclasses.replace(
        part.specifications, payload_kg=0.0, reach_mm=0.0))
    catalog = Catalog(parts_catalog.brands, [*parts_catalog.parts, blank])
    service = Service(catalog, installed=lambda _p: None)
    assert "mystery" in ids(service, type="arm", text="mystery")
    assert "mystery" not in ids(service, type="arm", min_rated_payload_kg=0)
    result, _ = service.search_parts(PartQuery(type="arm", min_rated_payload_kg=0,
                                               max_reach_mm=1e9))
    assert result.rejected.unknown["min_rated_payload_kg"] >= 1
    lp, _ = service.search_parts(PartQuery(text="crx10ia_lp"))
    assert lp.items[0].mass_kg is None  # not 0


def test_an_empty_search_explains_and_is_not_broadened(service):
    result, notes = service.search_parts(PartQuery(type="arm", min_rated_payload_kg=500,
                                                   collaborative=True))
    assert result.total == 0 and result.items == []
    assert [n.code for n in notes] == ["PART_NO_MATCH"]
    assert "without min_rated_payload_kg" in notes[0].next_action
    assert notes[0].severity == "info"
    _, notes = service.search_parts(PartQuery(brand="ur"))
    assert "universal_robots" in notes[0].next_action


def test_bad_ranges_stale_revisions_and_cursors(service):
    def code(query: PartQuery) -> str:
        with pytest.raises(DiagnosticError) as error:
            service.search_parts(query)
        return error.value.diagnostics[0].code

    assert code(PartQuery(min_reach_mm=2000, max_reach_mm=1000)) == "ARGUMENT_INVALID"
    assert code(PartQuery(catalog_revision="sha256:0000")) == "PART_CATALOG_CHANGED"
    first, _ = service.search_parts(PartQuery(type="arm", page_size=5))
    cursor = first.next_cursor
    assert code(PartQuery(type="base", cursor=cursor)) == "ARGUMENT_INVALID"
    assert code(PartQuery(type="arm", cursor="not a cursor")) == "ARGUMENT_INVALID"
    changed = Service(Catalog(service.catalog.brands, service.catalog.parts[1:]),
                      installed=lambda _p: None)
    with pytest.raises(DiagnosticError) as error:
        changed.search_parts(PartQuery(type="arm", page_size=5, cursor=cursor))
    assert error.value.diagnostics[0].code == "PART_CATALOG_CHANGED"
    with pytest.raises(DiagnosticError):
        changed.describe_part(DescribeQuery(id="ur10e",
                                            catalog_revision=service.catalog_revision))


def test_gripper_mass_payload_and_nominal_tcp(service):
    result, notes = service.describe_part(DescribeQuery(id="robotiq_2f85"))
    specs = result.specifications
    assert specs["rated_payload_kg"].value == 5 and specs["mass_kg"].value == 0.9
    assert "not including itself" in specs["rated_payload_kg"].trace.note
    assert "reach_mm" not in specs  # a gripper has none
    tcp = next(f for f in result.frames if f.name == "tcp")
    assert tcp.xyz_m == (0.0, 0.0, 0.149) and tcp.trace.confidence == "nominal"
    assert "not calibrated" in tcp.convention
    assert result.source.commit == FakeSource.commit and result.source.license == "BSD-3-Clause"
    assert not notes and result.unavailable == []


def test_joints_limits_mimics_and_meshes(service):
    result, _ = service.describe_part(DescribeQuery(id="robotiq_2f85"))
    joints = {j.name: j for j in result.joints}
    assert joints["finger_joint"].limit.lower == 0  # a real zero stays zero
    assert joints["right_knuckle_joint"].limit.upper == 0
    assert joints["right_knuckle_joint"].mimic.joint == "finger_joint"
    assert joints["right_knuckle_joint"].mimic.multiplier == -1
    assert joints["finger_joint"].trace.source.startswith("robotiq_description")
    assert [m.uri.rsplit("/", 1)[1] for m in result.meshes] == ["base.dae", "knuckle.dae"]
    assert all(m.sha256 is None for m in result.meshes)  # not readable here, and said so
    assert result.model_revision is None


def test_what_cannot_be_known_is_listed(parts_catalog):
    plain = Service(parts_catalog, expand=no_xacro, installed=lambda _p: False)
    result, notes = plain.describe_part(DescribeQuery(id="ur10e"))
    assert result.joints is None and result.available is False
    assert any("RUNTIME_XACRO_UNAVAILABLE" in gap for gap in result.unavailable)
    assert any(gap.startswith("source.commit") for gap in result.unavailable)
    assert notes[0].category == "environment"
    assert result.specifications["reach_mm"].value == 1300
    skipped, _ = plain.describe_part(DescribeQuery(id="ur10e", expand=False))
    assert any("expand was false" in gap for gap in skipped.unavailable)
    modified = Service(parts_catalog, expand=no_xacro, installed=lambda _p: True,
                       sources=lambda _p: FakeSource(changed=True))
    _, notes = modified.describe_part(DescribeQuery(id="ur10e", expand=False))
    assert [n.code for n in notes] == ["PART_SOURCE_MODIFIED"]


def test_missing_package_versus_no_such_part(parts_catalog):
    absent = dataclasses.replace(parts_catalog.get("ur10e"), id="ur99", package="ur_future")
    catalog = Catalog(parts_catalog.brands, parts_catalog.parts)
    catalog.unavailable = [absent]
    service = Service(catalog, installed=lambda _p: None)

    def code(part_id: str) -> str:
        with pytest.raises(DiagnosticError) as error:
            service.describe_part(DescribeQuery(id=part_id))
        return error.value.diagnostics[0].code

    assert code("ur99") == "RUNTIME_PACKAGE_UNAVAILABLE"
    assert code("ur98") == "PART_NOT_FOUND"
    result, _ = service.search_parts(PartQuery(type="arm", min_rated_payload_kg=12,
                                               min_reach_mm=1300))
    assert result.rejected.not_installed == 1
    _, notes = service.search_parts(PartQuery(text="ur99"))
    assert "ur_future" in notes[0].next_action


def test_installed_catalog_with_ros(workspace):
    """With sourced packages: hidden parts are remembered, and xacro gives the joints."""
    catalog = Catalog.installed()
    assert [p.id for p in catalog.unavailable] == ["ghost"]
    service = Service(catalog)
    with pytest.raises(DiagnosticError) as error:
        service.describe_part(DescribeQuery(id="ghost"))
    assert error.value.diagnostics[0].code == "RUNTIME_PACKAGE_UNAVAILABLE"
    if shutil.which("xacro") is None:
        pytest.skip("xacro is not installed")
    result, _ = service.describe_part(DescribeQuery(id="m_10ia"))
    assert result.available is True
    assert [(j.name, j.type, j.limit.lower) for j in result.joints if j.type != "fixed"] == \
        [("joint_1", "revolute", -1.0)]
    assert result.frames[1].link == "tool0"
    assert "specifications.mass_kg: not in the catalog" in result.unavailable


# The same answers over MCP ------------------------------------------------------------------

def test_mcp_client_gives_the_service_answers(service, parts_catalog):
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    root = Path(__file__).resolve().parents[1]
    catalog = root.parent / "rdsa_parts" / "catalog.yaml"
    queries = [
        {"type": "arm", "min_rated_payload_kg": 10, "min_reach_mm": 1300, "page_size": 100},
        {"type": "arm", "min_rated_payload_kg": 500},
        {"type": "end_effector", "text": "robotiq", "sort": "rated_payload"},
    ]

    async def main():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "rdsa.mcp", "--catalog-file", str(catalog)],
            cwd=str(root), env=with_path(root))
        async with Client(params) as client:
            searched = [await client.call_tool("search_parts", q) for q in queries]
            described = await client.call_tool("describe_part", {"id": "robotiq_2f85"})
            missing = await client.call_tool("describe_part", {"id": "nothing_here"})
            return searched, described, missing

    searched, described, missing = anyio.run(main)
    for query, answer in zip(queries, searched, strict=True):
        local, notes = Service(parts_catalog).search_parts(
            PartQuery(**query))
        assert not answer.is_error
        assert answer.structured_content["result"] == json.loads(local.model_dump_json())
        assert [d["code"] for d in answer.structured_content["diagnostics"]] == \
            [n.code for n in notes]
    assert "10 kg" not in searched[0].structured_content["summary"]  # ids, not guesses
    result = described.structured_content["result"]
    assert result["specifications"]["mass_kg"]["value"] == 0.9
    if shutil.which("xacro") is None:
        assert result["joints"] is None  # no xacro here: said, not invented
    assert missing.is_error and missing.structured_content["status"] == "blocked"
    assert missing.structured_content["diagnostics"][0]["code"] == "PART_NOT_FOUND"
