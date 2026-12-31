"""The engineering handover bundle (#317). Needs no ROS, renderer or GPU.

Three examples: the arm alone with no reports, the arm with its tool assembled from two
instances with passing reports and a baseline diff, and an intentionally failing one.
"""
from __future__ import annotations

import csv
import io
import json
from html.parser import HTMLParser

import pytest
from rdsa.changes import compare_models
from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import ArtifactIdentity, Runtime, Subject, producer, report
from rdsa.contracts.model import InstanceRecord, Quantity, Trace
from rdsa.handover import Evidence, handover
from rdsa.handover.__main__ import main
from rdsa.handover.render import FILES, bom, html, write
from rdsa.resolve import place_frames, read_urdf
from test_changes import SPACER, TABLE, digests, edited, urdf

ARM_LINKS = {"world", "base_link", *(f"link_{i}" for i in range(1, 7)), "flange"}


def arm_only():
    table = [row for row in TABLE if row[2] in ARM_LINKS]
    text = urdf(table)
    return read_urdf(text, digests=digests(text))


def assembled(text: str | None = None):
    text = text or urdf()
    model = read_urdf(text, digests=digests(text))
    tool = {"adapter", "palm", "finger_left", "finger_right", "tcp"}
    links = tuple(link.model_copy(update={"instance": "tool" if link.name in tool else "arm"})
                  for link in model.links)
    model = model.model_copy(update={"links": links, "instances": (
        InstanceRecord(id="arm", part="six_axis", kind="arm", package="demo_arm",
                       repository="https://example.com/demo_arm", commit="1a2b3c",
                       license="BSD-3-Clause"),
        InstanceRecord(id="tool", part="two_finger", kind="end_effector", package="demo_tool",
                       repository=None, commit="4d5e6f", license="Apache-2.0",
                       specifications={"payload": Quantity(value=5.0, unit="kg", trace=Trace(
                           provenance="sourced", confidence="datasheet",
                           source="demo_tool datasheet"))}))})
    trace = Trace(provenance="derived", formula="joint chain at zero")
    return model.model_copy(update={"frames": place_frames(model, [
        ("arm.flange", "arm", "flange", trace), ("tool.tcp", "tool", "tcp", trace)])})


def verification(status: str = "pass", digest: str = "sha256:" + "a" * 64):
    checks = [Check(id="urdf_parses", status="pass"), Check(id="one_tree", status="pass"),
              Check(id="colcon_build", status=status, summary="colcon build --parallel-workers 1",
                    diagnostics=(Diagnostic(code="PACKAGE_BUILD_FAILED",
                                            message="colcon build failed"),)
                    if status == "fail" else ())]
    return report("build", Subject(artifact=ArtifactIdentity(kind="directory", digest=digest,
                                                             files=12, bytes=4096)),
                  producer("ros2_description", "jazzy", "rdsa.export/1"), checks,
                  ["urdf_parses", "one_tree", "colcon_build", "pose_tcp"],
                  [Runtime(name="ros2", version="jazzy"), Runtime(name="colcon",
                                                                  version="0.18.4")])


DOCTOR_FAIL = {"schema_version": "rdsa.doctor/1", "status": "fail",
               "outcome": "verification_failed", "summary": "1 error",
               "input_digest": "sha256:" + "b" * 64,
               "groups": [{"id": "kinematics", "status": "fail", "errors": 1, "warnings": 0}],
               "findings": [{"id": "dx_1", "group": "kinematics", "code": "JOINT_AXIS_ZERO",
                             "severity": "error", "message": "joint_2 has an axis of length 0",
                             "entity": "joint_2", "next_action": "Give its axis."}],
               "not_tested": ["runtime"]}
STEPS = ("python3 -m rdsa.handover arm.urdf --out handover",
         "colcon build --parallel-workers 1 --packages-select demo_arm_bringup")


class Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.refs: list[str] = []
        self.tables: list[list[list[str]]] = []
        self.tags: list[str] = []
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        for key, value in attrs:
            if key in ("src", "href", "srcset", "data", "poster", "action"):
                self.refs.append(value or "")
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self.tables[-1].append([])
        elif tag in ("td", "th"):
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self.tables:
            self.tables[-1][-1].append("".join(self._cell).strip())
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse(text: str) -> Links:
    p = Links()
    p.feed(text)
    return p


def table(p: Links, first_header: str) -> list[list[str]]:
    return next(t for t in p.tables if t and t[0] and t[0][0] == first_header)


# Offline, complete and consistent -----------------------------------------------------------


@pytest.mark.parametrize("example", ["arm_only", "assembled", "failing"])
def test_the_bundle_opens_offline_and_reconciles_with_its_evidence(example, tmp_path):
    if example == "arm_only":
        bundle = handover(arm_only())
    elif example == "assembled":
        before = assembled()
        after = assembled(urdf(edited(palm_joint=((0, 0, SPACER + 0.015), (0, 0, 0), None))))
        bundle = handover(after, evidence=[Evidence(report=verification(),
                                                    recorded_at="2026-12-30T21:00:00Z",
                                                    location="reports/build.json")],
                          diff=compare_models(before, after, configurations={
                              "zero": {}, "home": {"joint_2": 1.5707963267948966}},
                              frames=["tool.tcp"], relative_to="arm.flange"),
                          reproduce=STEPS)
    else:
        bundle = handover(assembled(), evidence=[verification("fail")], doctor=DOCTOR_FAIL,
                          reproduce=STEPS)
    paths = write(bundle, tmp_path)
    assert [p.name for p in paths] == list(FILES)
    page = (tmp_path / "index.html").read_text()
    p = parse(page)
    # Nothing outside the bundle: anchors and the bundle's own files only.
    assert all(ref.startswith("#") or ref in FILES for ref in p.refs), p.refs
    assert "<script" not in page and "http" not in "".join(p.refs)
    data = json.loads((tmp_path / "handover.json").read_text())
    # The counts and status rows reconcile with the machine evidence.
    rows = table(p, "Status")[1:] if bundle.checks else []
    assert len(rows) == data["counts"]["checks"] == len(bundle.checks)
    for status, word in (("pass", "PASS"), ("fail", "FAIL"), ("not_run", "NOT RUN")):
        assert sum(r[0] == word for r in rows) == data["counts"][f"checks_{status}"]
    mounts, joints = [t for t in p.tables if t and t[0] and t[0][0] == "Joint"]
    assert len(mounts) - 1 == len(data["mounts"]) and len(joints) - 1 == len(data["joints"])
    shown = {r[0]: r[4] for r in joints[1:]}
    for joint in data["joints"]:  # every transform shown is the one in the JSON
        assert shown[joint["name"]] == "(" + ", ".join(f"{v:.6g}" for v in joint["xyz_m"]) + ")"
    assert len(table(p, "Link")[1:]) == data["counts"]["links"]


def test_values_trace_back_to_the_model_and_the_report():
    model = assembled()
    bundle = handover(model, evidence=[verification()], reproduce=STEPS)
    palm = next(j for j in bundle.joints if j.name == "palm_joint")
    assert palm.xyz_m == model.joint("palm_joint").origin.xyz == (0.0, 0.0, SPACER)
    assert [m.name for m in bundle.mounts] == ["mount", "adapter_joint"]
    tcp = next(f for f in bundle.frames if f.name == "tool.tcp")
    assert tcp.xyz_m == pytest.approx((0, 0, 1.62))
    row = next(c for c in bundle.checks if c.check == "colcon_build")
    r = verification()
    assert (row.status, row.binding, row.artifact) == ("pass", r.binding,
                                                       r.subject.artifact.digest)
    # A required check that did not run stays not_run, and the bundle is not a pass.
    assert next(c for c in bundle.checks if c.check == "pose_tcp").status == "not_run"
    assert bundle.status == "not_run"
    assert bundle.open_items[0] == "NOT RUN: 1 check"
    ros = next(t for t in bundle.targets if t.target == "ros2_description")
    assert ros.verified == "not_run" and ros.declared in ("accepted", "blocked")
    assert next(t for t in bundle.targets if t.target == "xacro").verified == "not_run"


def test_without_reports_or_a_renderer_the_report_is_still_useful():
    bundle = handover(arm_only())
    assert bundle.status == "not_run"
    assert "NOT RUN: no verification report is included" in bundle.open_items
    assert "No reproduction steps were given" in bundle.open_items
    page = html(bundle)
    assert '<section class="open"' in page and "@media print" in page
    assert "<svg" in page and 'role="img"' in page and "<title" in page


def test_failed_and_unchecked_items_come_first_and_stand_out_in_print():
    bundle = handover(assembled(), evidence=[verification("fail")], doctor=DOCTOR_FAIL,
                      reproduce=STEPS)
    assert bundle.status == "fail"
    assert [c.status for c in bundle.checks][:2] == ["fail", "not_run"]
    assert bundle.open_items[:3] == ("FAILED: 1 check", "NOT RUN: 1 check",
                                     "Robot Doctor: fail")
    page = html(bundle)
    assert page.index("Open items") < page.index('id="checks"') < page.index('id="joints"')
    assert ".open{border-width:4px}" in page  # thicker in print
    assert "JOINT_AXIS_ZERO" in page


# Redaction and escaping -----------------------------------------------------------------------


SECRET_DIR = "/home/shah/customers/acme"
EVIL = '<script>alert("x")</script>'


def confidential():
    text = urdf().replace('filename="meshes/collision/palm.stl"',
                          f'filename="file://{SECRET_DIR}/palm_collision.stl"').replace(
        'filename="meshes/visual/palm.stl"', 'filename="package://acme_secret/palm.stl"')
    model = assembled(text)
    joint = model.joint("palm_joint")
    joint = joint.model_copy(update={"trace": Trace(provenance="user",
                                                    source=f"{SECRET_DIR}/joints.xlsx")})
    links = tuple(link.model_copy(update={"name": EVIL}) if link.name == "finger_left" else link
                  for link in model.links)
    instances = tuple(r.model_copy(update={"part": "=HYPERLINK(\"http://x\")"})
                      if r.id == "tool" else r for r in model.instances)
    return model.model_copy(update={
        "joints": tuple(joint if j.name == "palm_joint" else j for j in model.joints),
        "links": links, "instances": instances, "name": "Acme Corp cell 7"})


def test_a_confidential_path_and_an_excluded_mesh_never_appear_in_the_redacted_bundle(tmp_path):
    private = ("Acme Corp",)
    bundle = handover(confidential(), mode="redacted", exclude=["package://acme_secret/*"],
                      private=private, evidence=[Evidence(report=verification(),
                                                          location=f"{SECRET_DIR}/r.json")],
                      reproduce=(f"cd {SECRET_DIR} && colcon build --parallel-workers 1",))
    write(bundle, tmp_path, private=private)
    for name in FILES:
        text = (tmp_path / name).read_text()
        for leak in (SECRET_DIR, "acme_secret", "Acme Corp", "palm_collision.stl", "/home/"):
            assert leak not in text, (name, leak)
    assert bundle.withheld_assets == 2
    palm = next(c for c in bundle.collision if c.link == "palm")
    assert palm.collision == ("mesh (withheld)",)
    # The local bundle keeps them, for the engineer's own use.
    local = handover(confidential())
    assert local.withheld_assets == 0
    assert any(SECRET_DIR in a.address for a in local.assets)


def test_writing_refuses_a_private_value_that_slipped_through(tmp_path):
    bundle = handover(confidential(), mode="redacted")
    with pytest.raises(ValueError, match="private value"):
        write(bundle, tmp_path, private=("cell 7",))
    assert not list(tmp_path.iterdir())


def test_malicious_labels_render_as_text(tmp_path):
    bundle = handover(confidential(), mode="redacted")
    page = html(bundle)
    assert "<script" not in page
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in page
    assert "script" not in parse(page).tags
    rows = list(csv.reader(io.StringIO(bom(bundle))))
    part = next(r for r in rows if r[1] == "tool")[2]
    assert part.startswith("'=")


# Stability ------------------------------------------------------------------------------------


def test_repeated_generation_is_stable_except_the_documented_metadata(tmp_path):
    def make(at):
        return handover(assembled(), evidence=[verification()], doctor=DOCTOR_FAIL,
                        reproduce=STEPS, generated_at=at)

    one, two = make("2026-12-30T21:00:00Z"), make("2026-12-31T08:00:00Z")
    assert one.digest == two.digest
    write(one, tmp_path / "one")
    write(two, tmp_path / "two")
    for name in FILES:
        a = (tmp_path / "one" / name).read_text().replace("2026-12-30T21:00:00Z", "T")
        b = (tmp_path / "two" / name).read_text().replace("2026-12-31T08:00:00Z", "T")
        assert a == b, name


def test_the_schema_file_is_current():
    import os
    from pathlib import Path

    from rdsa.handover import Handover

    path = Path(__file__).resolve().parents[2] / "schemas" / "handover-1.schema.json"
    text = json.dumps(Handover.model_json_schema(by_alias=True), indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text


def test_the_command_writes_a_bundle(tmp_path):
    (tmp_path / "arm.urdf").write_text(urdf(mesh=False))
    (tmp_path / "before.urdf").write_text(urdf(edited(
        palm_joint=((0, 0, 0.005), (0, 0, 0), None)), mesh=False))
    (tmp_path / "build.json").write_text(verification().model_dump_json(by_alias=True))
    (tmp_path / "doctor.json").write_text(json.dumps(DOCTOR_FAIL))
    out = tmp_path / "out"
    assert main([str(tmp_path / "arm.urdf"), "--out", str(out), "--report",
                 str(tmp_path / "build.json"), "--doctor", str(tmp_path / "doctor.json"),
                 "--baseline", str(tmp_path / "before.urdf"), "--redacted", "--step",
                 f"colcon build in {tmp_path}"]) == 0
    data = json.loads((out / "handover.json").read_text())
    assert data["changes"]["status"] == "changed" and data["doctor"]["status"] == "fail"
    assert str(tmp_path) not in (out / "index.html").read_text()
    assert main([str(tmp_path / "missing.urdf"), "--out", str(out)]) == 3
