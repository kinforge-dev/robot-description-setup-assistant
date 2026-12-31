"""Robot Doctor (#311): one diagnosis for the CLI, MCP and the web app, static by default.

The fixtures under fixtures/doctor are a synthetic three-link arm: doctor_clean_arm passes,
doctor_broken_arm has a missing collision mesh and a zero joint axis, and package files that
would run commands or reach the network if anything ran them.
"""
from __future__ import annotations

import http.server
import io
import json
import shutil
import sys
import threading
import zipfile
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.doctor import DoctorFilter, DoctorInput, DoctorReport, diagnose
from rdsa.doctor import profiles as doctor_profiles
from rdsa.doctor.cli import main
from rdsa.workspace import Workspace
from test_inspection import no_processes  # noqa: F401  (a fixture)
from test_workspace import snapshot

try:  # before a test with capsys replaces sys.stderr, which stdio_client binds when imported
    import mcp.client.stdio  # noqa: F401
except ImportError:
    pass

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "doctor"
MARKERS = [Path(f"/tmp/rdsa-doctor-marker-{name}")
           for name in ("cmake", "setup", "launch", "script", "xacro")]
COLLISION = "package://doctor_broken_arm/meshes/collision/link_1.stl"


@pytest.fixture
def inputs(tmp_path: Path) -> Path:
    """A copy of both fixture packages, as the input folder."""
    folder = tmp_path / "in"
    for name in ("doctor_clean_arm", "doctor_broken_arm"):
        shutil.copytree(FIXTURES / name, folder / name)
    return folder


def workspace(inputs: Path) -> Workspace:
    outputs = inputs.parent / "out"
    outputs.mkdir(exist_ok=True)
    return Workspace(inputs, outputs)


def by_code(report: DoctorReport) -> dict[str, list]:
    found: dict[str, list] = {}
    for finding in report.findings:
        found.setdefault(finding.code, []).append(finding)
    return found


def test_a_clean_package_passes(inputs):
    report = diagnose(workspace(inputs), DoctorInput(path="doctor_clean_arm"))
    assert report.status == "pass" and report.exit_code == 0 and report.outcome == "ok"
    assert [g.status for g in report.groups] == ["pass"] * 5
    assert [g.id for g in report.groups] == ["structure", "resources", "kinematics",
                                             "physical", "target"]
    assert not [f for f in report.findings if f.severity == "error"]
    assert report.entry == "doctor_clean_arm/urdf/arm.urdf"
    assert report.input_digest.startswith("sha256:") and len(report.inputs) == 8
    assert report.executed == () and report.profiles == ()


def test_a_broken_package_gives_both_faults_without_running_anything(inputs, no_processes):  # noqa: F811
    for marker in MARKERS:
        marker.unlink(missing_ok=True)
    before = snapshot(inputs)
    report = diagnose(workspace(inputs), DoctorInput(path="doctor_broken_arm"))
    found = by_code(report)
    mesh, = found["MESH_MISSING"]
    axis, = found["JOINT_AXIS_ZERO"]
    assert (mesh.entity, mesh.role, mesh.observed, mesh.group) == (
        "link:link_1", "collision mesh", COLLISION, "resources")
    assert (axis.entity, axis.group, axis.check) == ("joint:joint_2", "kinematics", "joints")
    assert mesh.primary and axis.primary and report.primary == (mesh.id, axis.id)
    assert mesh.repair is not None and mesh.repair.kind == "set_mesh"
    assert mesh.repair.inspection_id.startswith("dg_")
    assert axis.repair is None  # an axis needs the engineer, not a guess
    assert mesh.next_action and axis.next_action
    groups = {g.id: g.status for g in report.groups}
    assert groups == {"structure": "pass", "resources": "fail", "kinematics": "fail",
                      "physical": "pass", "target": "pass"}
    assert report.status == "fail" and report.exit_code == 1
    # The xacro beside the URDF is reported, never expanded.
    assert "XACRO_NOT_EXPANDED" in found
    assert report.executed == ()
    assert not [m for m in MARKERS if m.exists()]
    assert snapshot(inputs) == before


def test_remote_references_are_never_fetched(inputs, no_processes):  # noqa: F811
    hits: list[str] = []

    class Count(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Count)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        urdf = inputs / "doctor_clean_arm" / "urdf" / "arm.urdf"
        remote = f"http://127.0.0.1:{server.server_port}/tool0.stl"
        urdf.write_text(urdf.read_text().replace(
            "package://doctor_clean_arm/meshes/visual/tool0.stl", remote))
        report = diagnose(workspace(inputs), DoctorInput(path="doctor_clean_arm"))
    finally:
        server.shutdown()
    assert hits == []
    fetched, = by_code(report)["MESH_REMOTE_NOT_FETCHED"]
    assert fetched.observed == remote and fetched.group == "resources"
    assert {g.id: g.status for g in report.groups}["resources"] == "unknown"
    assert report.status == "unknown" and report.exit_code == 1


def test_an_ambiguous_entry_point_asks_for_a_choice(inputs):
    second = inputs / "doctor_clean_arm" / "urdf" / "other.urdf"
    second.write_text((inputs / "doctor_clean_arm" / "urdf" / "arm.urdf").read_text())
    report = diagnose(workspace(inputs), DoctorInput(path="doctor_clean_arm"))
    assert report.needs_choice and report.outcome == "needs_input" and report.exit_code == 6
    assert set(report.entry_points) == {"doctor_clean_arm/urdf/arm.urdf",
                                        "doctor_clean_arm/urdf/other.urdf"}
    assert report.status != "pass"
    chosen = diagnose(workspace(inputs), DoctorInput(path="doctor_clean_arm",
                                                     entry="urdf/other.urdf"))
    assert chosen.status == "pass" and chosen.entry.endswith("other.urdf")


def test_a_missing_runtime_is_not_run_and_never_passes(inputs, monkeypatch, no_processes):  # noqa: F811
    monkeypatch.setattr(doctor_profiles, "mujoco_version", lambda: None)
    report = diagnose(workspace(inputs), DoctorInput(path="doctor_clean_arm",
                                                     profiles=("mujoco",)))
    check = next(c for c in report.checks if c.id == "runtime.mujoco")
    assert check.status == "not_run" and check.required
    assert report.status == "not_run" and report.exit_code == 3
    assert report.outcome == "toolchain_unavailable"
    assert {g.id: g.status for g in report.groups}["target"] == "not_run"
    missing, = by_code(report)["RUNTIME_MUJOCO_UNAVAILABLE"]
    assert missing.category == "environment" and "pip install mujoco" in missing.next_action
    assert report.profiles[0].status == "not_run" and report.executed == ()
    assert "runtime.mujoco" in report.next_checks


def test_a_named_target_without_its_profile_is_not_run(inputs):
    report = diagnose(workspace(inputs), DoctorInput(path="doctor_clean_arm", target="mujoco"))
    assert report.status == "not_run" and report.exit_code == 3


def test_an_unknown_profile_is_refused(inputs):
    with pytest.raises(DiagnosticError) as refused:
        diagnose(workspace(inputs), DoctorInput(path="doctor_clean_arm", profiles=("gazebo",)))
    assert refused.value.diagnostics[0].code == "OPERATION_NOT_ALLOWED"
    assert "mujoco" in refused.value.diagnostics[0].expected
    with pytest.raises(DiagnosticError):
        doctor_profiles.select(["mujoco"], allowed=())


def test_a_blocked_profile_does_not_start(inputs):
    urdf = inputs / "doctor_clean_arm" / "urdf" / "arm.urdf"
    urdf.write_text(urdf.read_text().replace('<child link="tool0"/>', '<child link="nowhere"/>'))
    monkey = doctor_profiles.mujoco_version
    try:
        doctor_profiles.mujoco_version = lambda: "4.2.0"  # type: ignore[assignment]
        report = diagnose(workspace(inputs), DoctorInput(path="doctor_clean_arm",
                                                         profiles=("mujoco",)))
    finally:
        doctor_profiles.mujoco_version = monkey  # type: ignore[assignment]
    assert report.executed == ()
    assert next(c for c in report.checks if c.id == "runtime.mujoco").status == "not_run"
    found = by_code(report)
    roots, = found["MULTIPLE_ROOTS"]
    missing, = found["JOINT_LINK_MISSING"]
    assert not roots.primary and roots.caused_by == (missing.id,) and missing.primary
    assert missing.id in report.primary and roots.id not in report.primary


def test_a_filter_chooses_what_is_shown_never_the_status(inputs):
    everything = diagnose(workspace(inputs), DoctorInput(path="doctor_broken_arm"))
    kinematics = diagnose(workspace(inputs), DoctorInput(
        path="doctor_broken_arm", filter=DoctorFilter(groups=("kinematics",))))
    errors = diagnose(workspace(inputs), DoctorInput(
        path="doctor_broken_arm", filter=DoctorFilter(min_severity="error")))
    axis = by_code(everything)["JOINT_AXIS_ZERO"][0].id
    assert kinematics.shown == (axis,)
    assert set(errors.shown) == set(everything.primary)
    for filtered in (kinematics, errors):
        assert filtered.status == everything.status and filtered.exit_code == 1
        assert filtered.groups == everything.groups and filtered.primary == everything.primary
        assert filtered.findings == everything.findings


def test_a_partial_repair_keeps_unrelated_failures_with_their_ids(inputs, no_processes):  # noqa: F811
    """The staged repair transcript: map the missing collision mesh, as plan_repair does with a
    mapping the user confirmed, in a copy; diagnose the copy against the original."""
    original = snapshot(inputs / "doctor_broken_arm")
    staged = inputs / "staged" / "doctor_broken_arm"
    shutil.copytree(inputs / "doctor_broken_arm", staged)
    urdf = staged / "urdf" / "arm.urdf"
    urdf.write_text(urdf.read_text().replace(
        COLLISION, "package://doctor_broken_arm/meshes/visual/link_1.stl"))
    before = diagnose(workspace(inputs), DoctorInput(path="doctor_broken_arm"))
    after = diagnose(workspace(inputs), DoctorInput(path="staged/doctor_broken_arm",
                                                    compare_with="doctor_broken_arm"))
    mesh = by_code(before)["MESH_MISSING"][0]
    axis = by_code(before)["JOINT_AXIS_ZERO"][0]
    comparison = after.comparison
    assert comparison is not None
    assert [c.id for c in comparison.resolved] == [mesh.id]
    assert axis.id in [c.id for c in comparison.remaining]
    assert comparison.new == ()
    assert by_code(after)["JOINT_AXIS_ZERO"][0].id == axis.id  # same finding, same id
    assert after.status == "fail" and comparison.baseline_status == "fail"
    assert {g.id: g.status for g in after.groups}["resources"] == "pass"
    # Each report is bound to its own bytes, and the original is unchanged.
    assert comparison.baseline_digest == before.input_digest
    assert comparison.digest == after.input_digest != before.input_digest
    assert snapshot(inputs / "doctor_broken_arm") == original


def test_ids_are_the_same_for_a_folder_a_zip_and_a_copy(inputs, tmp_path):
    folder = diagnose(workspace(inputs), DoctorInput(path="doctor_broken_arm"))
    archive = inputs / "broken.zip"
    with zipfile.ZipFile(archive, "w") as out:
        for file in sorted((inputs / "doctor_broken_arm").rglob("*")):
            if file.is_file():
                out.write(file, file.relative_to(inputs / "doctor_broken_arm").as_posix())
    zipped = diagnose(workspace(inputs), DoctorInput(path="broken.zip"))
    nested = inputs / "deep" / "er"
    shutil.copytree(inputs / "doctor_broken_arm", nested / "doctor_broken_arm")
    copied = diagnose(workspace(inputs), DoctorInput(path="deep/er/doctor_broken_arm"))
    ids = [f.id for f in folder.findings]
    assert ids == [f.id for f in zipped.findings] == [f.id for f in copied.findings]
    again = diagnose(workspace(inputs), DoctorInput(path="doctor_broken_arm"))
    assert again.model_dump() == folder.model_dump()  # deterministic, order included


def test_the_cli_prints_text_or_json_and_exits_with_the_outcome(inputs, capsys, monkeypatch):
    monkeypatch.chdir(inputs)
    assert main(["doctor_clean_arm"]) == 0
    assert "PASS" in capsys.readouterr().out
    assert main(["doctor_broken_arm", "--min-severity", "error"]) == 1
    shown = capsys.readouterr().out
    assert "MESH_MISSING" in shown and "JOINT_AXIS_ZERO" in shown
    assert "XACRO_NOT_EXPANDED" not in shown and "not shown by the filter" in shown
    assert "Exit 1" in shown
    assert main(["doctor_broken_arm", "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["schema_version"] == "rdsa.doctor/1" and data["exit_code"] == 1
    assert main(["doctor_clean_arm", "--profile", "mujoco", "--json"]) in (0, 3)
    capsys.readouterr()
    assert main(["../in/doctor_clean_arm", "--root", str(inputs.parent), "--json"]) == 0
    capsys.readouterr()
    assert main(["/etc/passwd", "--root", str(inputs)]) == 2
    assert "WORKSPACE" in capsys.readouterr().err
    (inputs / "doctor_clean_arm" / "urdf" / "b.urdf").write_text("<robot name='b'/>")
    assert main(["doctor_clean_arm"]) == 6
    assert "--entry" in capsys.readouterr().out


def test_the_cli_runs_as_a_module(inputs):
    import subprocess

    from conftest import with_path

    done = subprocess.run([sys.executable, "-m", "rdsa.doctor", "doctor_broken_arm", "--json"],
                          cwd=inputs, capture_output=True, text=True,
                          env=with_path(Path(__file__).resolve().parents[1]), check=False)
    assert done.returncode == 1, done.stderr
    assert json.loads(done.stdout)["status"] == "fail"


def test_cli_mcp_and_web_give_the_same_ids(inputs, monkeypatch, capsys):
    from fastapi.testclient import TestClient
    from rdsa.catalog import Catalog
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS, Context
    from rdsa.server import create_app

    monkeypatch.chdir(inputs)
    main(["doctor_broken_arm", "--json"])
    cli = json.loads(capsys.readouterr().out)
    outputs = inputs.parent / "out"
    outputs.mkdir(exist_ok=True)
    context = Context(load_catalog=lambda: None, inputs=inputs, outputs=outputs)
    answer = server.call(context, TOOLS["diagnose_description"], {"path": "doctor_broken_arm"})
    mcp = answer.model_dump(mode="json")
    assert mcp["status"] == "ok" and mcp["result"]["status"] == "fail"
    assert {d["code"] for d in mcp["diagnostics"]} == {"MESH_MISSING", "JOINT_AXIS_ZERO"}
    upload = io.BytesIO()
    with zipfile.ZipFile(upload, "w") as out:
        for file in sorted((inputs / "doctor_broken_arm").rglob("*")):
            if file.is_file():
                out.write(file, file.relative_to(inputs).as_posix())
    with TestClient(create_app(Catalog([], []))) as client:
        web = client.post("/api/doctor", params={"name": "doctor_broken_arm.zip"},
                          content=upload.getvalue())
        assert web.status_code == 200, web.text
        refused = client.post("/api/doctor", params={"name": "../x.urdf"}, content=b"<robot/>")
        foreign = client.post("/api/doctor", params={"name": "x.urdf"}, content=b"<robot/>",
                              headers={"origin": "https://elsewhere.example"})
    assert refused.status_code == 400 and foreign.status_code == 403
    ids = [f["id"] for f in cli["findings"]]
    assert ids == [f["id"] for f in mcp["result"]["findings"]]
    assert ids == [f["id"] for f in web.json()["findings"]]
    assert cli["primary"] == mcp["result"]["primary"] == web.json()["primary"]


def test_the_mcp_tool_asks_for_a_choice(inputs):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS, Context

    (inputs / "doctor_clean_arm" / "urdf" / "b.urdf").write_text("<robot name='b'/>")
    context = Context(load_catalog=lambda: None, inputs=inputs)
    answer = server.call(context, TOOLS["diagnose_description"], {"path": "doctor_clean_arm"})
    data = answer.model_dump(mode="json")
    assert data["status"] == "needs_input" and data["needs"]["field"] == "entry"
    assert len(data["needs"]["options"]) == 2



@pytest.mark.skipif(doctor_profiles.mujoco_version() is None, reason="MuJoCo is not installed")
def test_mujoco_compiles_the_clean_arm_and_refuses_a_massless_link(inputs):
    clean = diagnose(workspace(inputs), DoctorInput(path="doctor_clean_arm",
                                                    profiles=("mujoco",)))
    assert clean.status == "pass" and clean.executed == ("mujoco.compile",)
    run, = clean.profiles
    assert run.status == "pass" and run.runtime["mujoco"] == doctor_profiles.mujoco_version()
    assert "3 bodies, 2 joints" in run.scope and "Nothing was simulated" in run.scope
    urdf = inputs / "doctor_clean_arm" / "urdf" / "arm.urdf"
    text = urdf.read_text()
    start = text.index("<inertial>", text.index('<link name="tool0">'))
    end = text.index("</inertial>", start) + len("</inertial>")
    urdf.write_text(text[:start] + text[end:])
    massless = diagnose(workspace(inputs), DoctorInput(path="doctor_clean_arm",
                                                       profiles=("mujoco",)))
    assert massless.status == "fail" and massless.exit_code == 1
    refused, = by_code(massless)["MUJOCO_COMPILE_FAILED"]
    inertial, = by_code(massless)["INERTIAL_MISSING"]
    assert refused.category == "artifact" and refused.group == "target"
    assert inertial.entity == "link:tool0" and inertial.severity == "warning"
    assert not (inputs.parent / "out" / ".rdsa-staging").exists() or not any(
        (inputs.parent / "out" / ".rdsa-staging").iterdir())
    broken = diagnose(workspace(inputs), DoctorInput(path="doctor_broken_arm",
                                                     profiles=("mujoco",)))
    unresolved, = by_code(broken)["MESH_NOT_RESOLVED"]
    assert unresolved.caused_by == (by_code(broken)["MESH_MISSING"][0].id,)
    assert broken.executed == ()  # a mesh it cannot give MuJoCo: nothing is started


def test_diagnose_description_over_a_real_stdio_client(inputs):
    pytest.importorskip("mcp")
    import anyio
    from conftest import with_path
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    root = Path(__file__).resolve().parents[1]
    outputs = inputs.parent / "out"
    outputs.mkdir(exist_ok=True)

    async def run():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "rdsa.mcp", "--input", str(inputs),
                                          "--output", str(outputs)],
            cwd=str(root), env=with_path(root))
        async with Client(params) as client:
            names = [t.name for t in (await client.list_tools()).tools]
            answer = await client.call_tool("diagnose_description",
                                            {"path": "doctor_broken_arm"})
            return names, answer

    names, answer = anyio.run(run)
    assert {"diagnose_description", "inspect_description"} <= set(names)
    data = answer.structured_content
    local = diagnose(workspace(inputs), DoctorInput(path="doctor_broken_arm"))
    assert data["result"]["primary"] == list(local.primary)
    assert data["result"]["executed"] == []


def test_the_web_app_fixture_is_the_report_of_today(inputs, monkeypatch):
    """frontend/src/__tests__/doctorReport.json is the report of the broken fixture, as the
    server sends it. RDSA_WRITE_CASES=1 writes it again."""
    import os

    fixture = Path(__file__).resolve().parents[2] / "frontend" / "src" / "__tests__" / \
        "doctorReport.json"
    report = diagnose(workspace(inputs), DoctorInput(path="doctor_broken_arm"))
    data = report.model_dump(mode="json")
    if os.environ.get("RDSA_WRITE_CASES"):
        fixture.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    saved = json.loads(fixture.read_text())
    assert saved == data
