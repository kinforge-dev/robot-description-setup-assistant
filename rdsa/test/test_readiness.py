"""Target readiness (#331): what stored reports support for a target, and nothing more.

The reports are the real ones: VerificationReports from contracts.evidence.report(), physical
audits of rules.physical, Robot Doctor reports of the doctor fixtures, and runtime gate reports
in the 1.0 shape of #316 (rdsa/rdsa/verify/runtime_gate.py on that branch).
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
from rdsa.contracts.diagnostics import Check, DiagnosticError
from rdsa.contracts.evidence import (
    ArtifactIdentity,
    Runtime,
    Subject,
    digest_of,
    identify,
    producer,
    report,
)
from rdsa.readiness import Current, from_reports
from rdsa.readiness.cli import main
from rdsa.readiness.evidence import physical_report, read
from rdsa.readiness.profiles import CAPABILITIES, PROFILES
from rdsa.readiness.render import markdown, text
from rdsa.resolve import read_urdf
from rdsa.rules.physical import audit

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "doctor"
BYTES = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
OPTIONS = {"inertiafromgeom": False}


# Reports -----------------------------------------------------------------------------------


def verification(target: str, checks: dict[str, str], *, level: str = "simulation",
                 digest: str = BYTES, options: dict[str, Any] | None = None,
                 runtimes: tuple[Runtime, ...] = ()) -> dict[str, Any]:
    made = report(level, Subject(artifact=ArtifactIdentity(kind="directory", digest=digest,
                                                           files=3, bytes=100)),
                  producer(target, "1", "rdsa-test 1", OPTIONS if options is None else options),
                  [Check(id=k, status=v) for k, v in checks.items()  # type: ignore[arg-type]
                   if v != "absent"], required=checks, runtimes=runtimes)
    return made.model_dump(mode="json", by_alias=True)


def model(*, effort: str = "10", velocity: str = "1", masses: bool = True) -> Any:
    inside = ('<inertial><mass value="{m}"/><inertia ixx="{i}" ixy="0" ixz="0" iyy="{i}" '
              'iyz="0" izz="{i}"/></inertial>')
    box = '<visual><geometry><box size="0.1 0.1 0.1"/></geometry></visual>'
    base = (inside.format(m=1.0, i=0.01) if masses else "") + box
    part = (inside.format(m=0.5, i=0.001) if masses else "") + box
    return read_urdf(f"""<robot name="r"><link name="world"/>
      <joint name="fix" type="fixed"><parent link="world"/><child link="base"/></joint>
      <link name="base">{base}</link><link name="part">{part}</link>
      <joint name="turn" type="revolute"><parent link="base"/><child link="part"/>
        <axis xyz="0 0 1"/>
        <limit lower="-1" upper="1" effort="{effort}" velocity="{velocity}"/></joint></robot>""")


def physical(profile: str, *, actuated: bool = False, revision: str | None = BYTES,
             **kwargs: Any) -> dict[str, Any]:
    return physical_report(audit(model(**kwargs), profile, actuated=actuated), revision)


@pytest.fixture(scope="module")
def doctor() -> dict[str, dict[str, Any]]:
    """The Doctor reports of both fixture packages, as rdsa-doctor --json writes them."""
    from rdsa.doctor import DoctorInput, diagnose
    from rdsa.workspace import Workspace

    found = {}
    folder = Path(__file__).resolve().parent / ".readiness-doctor"
    shutil.rmtree(folder, ignore_errors=True)
    try:
        (folder / "out").mkdir(parents=True)
        for name in ("doctor_clean_arm", "doctor_broken_arm"):
            shutil.copytree(FIXTURES / name, folder / "in" / name)
            done = diagnose(Workspace(folder / "in", folder / "out"), DoctorInput(path=name))
            found[name] = json.loads(done.model_dump_json(by_alias=True))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return found


def gate(statuses: dict[str, dict[str, str]], *, jaw: bool = False, digest: str = BYTES,
         versions: dict[str, str] | None = None) -> dict[str, Any]:
    """A runtime gate report of #316, version 1.0: per runtime its checks, then the verdict."""
    versions = versions or {"tf": "jazzy", "mujoco": "3.3.0"}
    sections = []
    for runtime in ("tf", "mujoco"):
        names = ["ran", "root", "frames", "joint_direction", "limits"] + (
            ["jaw_opening"] if jaw else [])
        given = statuses.get(runtime, {})
        checks = [{"id": f"{runtime}.{n}", "status": given.get(n, given.get("*", "not_run")),
                   "required": True, "summary": "", "diagnostics": []} for n in names]
        ran = checks[0]["status"] != "not_run"
        sections.append({
            "runtime": runtime, "required": True,
            "status": "pass" if all(c["status"] == "pass" for c in checks) else "not_run",
            "versions": [{"name": "ros2" if runtime == "tf" else runtime,
                          "version": versions[runtime]}] if ran else [],
            "artifact": {"kind": "directory", "digest": digest, "files": 3, "bytes": 100}
            if ran else None,
            "checks": checks + [{"id": f"{runtime}.bounded_step", "status": "fail",
                                 "required": False, "summary": "", "diagnostics": []}]})
    each = [s["checks"] for s in sections]
    paired = "pass" if all(c["status"] == "pass" for cs in each for c in cs if c["required"]) \
        else "fail" if any(c["status"] == "fail" for cs in each for c in cs if c["required"]) \
        else "not_run"
    data = {"schema": "rdsa.runtime-gate", "version": "1.0", "scope": "kinematics only",
            "subject": {"model_revision": "r1"}, "runtimes": sections,
            "paired": {"id": "paired_runtime", "status": paired, "summary": "",
                       "diagnostics": []}, "status": paired, "rows": []}
    data["verdict_sha256"] = digest_of({k: v for k, v in data.items() if k != "runtimes"})
    return data


def rows(matrix: Any) -> dict[str, str]:
    return {r.capability: r.status for r in matrix.rows}


def row(matrix: Any, capability: str) -> Any:
    return next(r for r in matrix.rows if r.capability == capability)


# Table: the projection --------------------------------------------------------------------

MJCF_STATIC = verification("mjcf", {"mjcf_files": "pass", "mjcf_compile": "not_run"},
                           level="compile")
PASSING_GATE = gate({"tf": {"*": "pass"}, "mujoco": {"*": "pass"}})
ROS_BUILT = ("ros.json", verification("ros2_description", {"build": "pass"}, level="build"))

CASES = [
    # (name, target, reports, features, current, expected rows)
    ("static geometry passes while MuJoCo is not run", "mjcf",
     lambda d: [("clean.json", d["doctor_clean_arm"]), ("mjcf.json", MJCF_STATIC)], (), None,
     {"geometry": "pass", "kinematics": "pass", "runtime": "not_run",
      "paired_runtime": "not_run", "planning": "inapplicable"}),
    ("a USD read never passes the Isaac articulation", "isaac_sim",
     lambda d: [("clean.json", d["doctor_clean_arm"]),
                ("usd.json", verification("usd_stage", {"usd_stage": "pass",
                                                        "usd_poses_zero": "pass"},
                                          level="stage")),
                ("isaac.json", physical("isaac"))], (), None,
     {"geometry": "pass", "runtime": "not_run", "paired_runtime": "not_run",
      "dynamics.passive": "pass"}),
    ("the same USD read passes the USD stage's own runtime row", "usd_stage",
     lambda d: [("clean.json", d["doctor_clean_arm"]),
                ("usd.json", verification("usd_stage", {"usd_stage": "pass",
                                                        "usd_poses_zero": "pass"},
                                          level="stage"))], (), None,
     {"runtime": "pass", "paired_runtime": "inapplicable"}),
    ("missing drive limits fail driven dynamics while passive passes", "mjcf",
     lambda d: [("clean.json", d["doctor_clean_arm"]),
                ("mjcf-physics.json", physical("mjcf", actuated=True, effort="0",
                                               velocity="0"))], (), None,
     {"dynamics.passive": "pass", "dynamics.driven": "fail"}),
    ("drives with limits but no gains are unknown, never pass", "mjcf",
     lambda d: [("clean.json", d["doctor_clean_arm"]),
                ("mjcf-physics.json", physical("mjcf", actuated=True))], (), None,
     {"dynamics.passive": "pass", "dynamics.driven": "unknown"}),
    ("no masses fail passive and leave driven without a claim", "mjcf",
     lambda d: [("clean.json", d["doctor_clean_arm"]),
                ("mjcf-physics.json", physical("mjcf", masses=False))], (), None,
     {"dynamics.passive": "fail", "dynamics.driven": "not_run"}),
    ("no reports: no positive claim anywhere", "ros2_description", lambda d: [], (), None,
     {c.id: s for c in CAPABILITIES for s in ["inapplicable" if c.id in PROFILES[
         "ros2_description"].inapplicable or c.features else "not_run"]}),
    ("a broken description fails geometry and kinematics", "ros2_description",
     lambda d: [("broken.json", d["doctor_broken_arm"])], (), None,
     {"geometry": "fail", "kinematics": "fail", "planning": "fail", "runtime": "not_run"}),
    ("a passing gate passes TF and paired runtimes of the package", "ros2_description",
     lambda d: [("clean.json", d["doctor_clean_arm"]), ("gate.json", PASSING_GATE),
                ("ros.json", verification("ros2_description", {"build": "pass",
                                                               "check": "pass"},
                                          level="runtime"))], (), None,
     {"runtime": "pass", "paired_runtime": "pass"}),
    ("a runtime without its kinematics is unknown, not pass", "ros2_description",
     lambda d: [("broken.json", d["doctor_broken_arm"]), ("gate.json", PASSING_GATE),
                ("ros.json", verification("ros2_description", {"build": "pass",
                                                               "check": "pass"},
                                          level="runtime"))], (), None,
     {"kinematics": "fail", "runtime": "unknown", "paired_runtime": "unknown"}),
    ("a missing MuJoCo leaves the paired runtime not run", "ros2_description",
     lambda d: [("clean.json", d["doctor_clean_arm"]), ROS_BUILT,
                ("gate.json", gate({"tf": {"*": "pass"}}))], (), None,
     {"runtime": "pass", "paired_runtime": "not_run"}),
    ("a failed MuJoCo frame fails the paired runtime", "mjcf",
     lambda d: [("clean.json", d["doctor_clean_arm"]),
                ("gate.json", gate({"tf": {"*": "pass"},
                                    "mujoco": {"*": "pass", "frames": "fail"}}))], (), None,
     {"runtime": "fail", "paired_runtime": "fail"}),
    ("gripper motion passes, force and contact have no check", "mjcf",
     lambda d: [("clean.json", d["doctor_clean_arm"]),
                ("gate.json", gate({"tf": {"*": "pass"}, "mujoco": {"*": "pass"}},
                                   jaw=True))], (), None,
     {"gripper.motion": "pass", "gripper.force": "not_run", "contact": "not_run"}),
    ("a gripper without a jaw report has no motion claim", "mjcf",
     lambda d: [("clean.json", d["doctor_clean_arm"])], ("gripper",), None,
     {"gripper.motion": "not_run", "gripper.force": "not_run"}),
    ("Isaac Sim gripper motion has no check here", "isaac_sim",
     lambda d: [("gate.json", gate({"tf": {"*": "pass"}, "mujoco": {"*": "pass"}},
                                   jaw=True))], (), None,
     {"gripper.motion": "not_run", "paired_runtime": "not_run"}),
    ("a URDF claims no runtime, dynamics or gripper", "urdf",
     lambda d: [("clean.json", d["doctor_clean_arm"]), ("gate.json", PASSING_GATE)], (), None,
     {"geometry": "pass", "runtime": "inapplicable", "dynamics.driven": "inapplicable",
      "paired_runtime": "inapplicable"}),
    ("evidence about other bytes is stale and not counted", "mjcf",
     lambda d: [("mjcf.json", verification("mjcf", {"mjcf_compile": "pass",
                                                    "mjcf_poses": "pass"}))], (),
     {"subjects": [OTHER]}, {"runtime": "not_run"}),
    ("the same evidence counts when its bytes are current", "mjcf",
     lambda d: [("clean.json", d["doctor_clean_arm"]),
                ("mjcf.json", verification("mjcf", {"mjcf_compile": "pass",
                                                    "mjcf_poses": "pass"}))], (),
     lambda d: {"subjects": [BYTES, d["doctor_clean_arm"]["input_digest"]]}, {"runtime": "pass"}),
    ("other export options make the evidence stale", "mjcf",
     lambda d: [("mjcf.json", verification("mjcf", {"mjcf_compile": "pass",
                                                    "mjcf_poses": "pass"}))], (),
     {"options_sha256": {"mjcf": digest_of({"inertiafromgeom": True})}},
     {"runtime": "not_run"}),
    ("another installed runtime version makes the evidence stale", "mjcf",
     lambda d: [("gate.json", gate({"tf": {"*": "pass"}, "mujoco": {"*": "pass"}}))], (),
     {"runtimes": {"mujoco": "3.4.0"}}, {"runtime": "not_run"}),
]


@pytest.mark.parametrize("name,target,reports,features,current,expected", CASES,
                         ids=[c[0] for c in CASES])
def test_projection(doctor, name, target, reports, features, current, expected):
    if callable(current):
        current = current(doctor)
    matrix = from_reports(target, reports(doctor), features, current)
    assert {k: v for k, v in rows(matrix).items() if k in expected} == expected, text(matrix)


# Properties ------------------------------------------------------------------------------


def test_pass_rows_link_their_evidence_and_others_do_not(doctor):
    matrix = from_reports("ros2_description", [
        ("clean.json", doctor["doctor_clean_arm"]), ROS_BUILT, ("gate.json", PASSING_GATE)])
    geometry = row(matrix, "geometry")
    assert geometry.status == "pass"
    digest = doctor["doctor_clean_arm"]["input_digest"]
    assert geometry.evidence == (f"clean.json#{digest[:19]}:doctor.geometry.collision",
                                 f"clean.json#{digest[:19]}:doctor.geometry.visual")
    paired = row(matrix, "paired_runtime")
    assert paired.evidence == (
        f"gate.json#{PASSING_GATE['verdict_sha256'][:19]}:gate.paired_runtime",)
    for failing in (r for r in matrix.rows if r.status != "pass"):
        assert failing.evidence == ()


def test_stale_evidence_is_visible_with_its_reason():
    data = verification("mjcf", {"mjcf_compile": "pass", "mjcf_poses": "pass"},
                        runtimes=(Runtime(name="mujoco", version="3.3.0"),))
    matrix = from_reports("mjcf", [("mjcf.json", data)], current=Current(
        subjects=(OTHER,), options_sha256={"mjcf": digest_of({"x": 1})},
        runtimes={"mujoco": "3.4.0"}))
    runtime = row(matrix, "runtime")
    assert runtime.status == "not_run" and runtime.freshness == "stale"
    stale = {d.code for m in runtime.requirements for s in m.evidence for d in s.stale}
    assert stale == {"REPORT_STALE_BYTES", "REPORT_PRODUCER_CHANGED", "REPORT_RUNTIME_CHANGED"}
    assert "Verify the current export again" in (runtime.next_action or "")
    assert "STALE" in text(matrix)


def test_optional_gate_checks_never_count():
    """mujoco.bounded_step fails in every gate above, and is required: false there."""
    matrix = from_reports("mjcf", [("gate.json", PASSING_GATE)])
    assert row(matrix, "runtime").requirements[0].status == "pass"
    assert all(s.key != "gate.mujoco.bounded_step" for m in row(matrix, "runtime").requirements
               for s in m.evidence)


def test_every_target_has_every_capability_once(doctor):
    for target in PROFILES:
        matrix = from_reports(target, [("clean.json", doctor["doctor_clean_arm"])])
        assert [r.capability for r in matrix.rows] == [c.id for c in CAPABILITIES]
        assert "certif" in matrix.notice
        for r in matrix.rows:
            if r.status == "pass":
                assert r.evidence and r.not_claimed, (target, r.capability)


def test_the_matrix_digest_follows_its_content(doctor):
    reports = [("clean.json", doctor["doctor_clean_arm"])]
    first = from_reports("mjcf", reports)
    assert first.digest == from_reports("mjcf", reports).digest
    assert first.digest != from_reports("mjcf", reports, ["gripper"]).digest


@pytest.mark.parametrize("data,message", [
    ([], "a report is a JSON object"),
    ({"schema": "something.else"}, "no reader"),
    ({"schema": "rdsa.runtime-gate", "version": "2.0"}, "is not 1.x"),
    ({"schema": "rdsa.verification-report", "producer": {"target": "mjcf"},
      "checks": [{"id": "x", "status": "maybe"}]}, "status"),
    ({"schema": "rdsa.doctor/1", "checks": "no"}, "no list of checks"),
])
def test_unreadable_reports_are_refused(data, message):
    with pytest.raises(DiagnosticError) as raised:
        read(data, "bad.json")
    found = raised.value.diagnostics[0]
    assert found.code == "READINESS_REPORT_INVALID" and message in found.message


def test_an_unknown_target_is_refused():
    with pytest.raises(DiagnosticError) as raised:
        from_reports("gazebo", [])
    assert raised.value.diagnostics[0].code == "READINESS_TARGET_UNKNOWN"


def test_the_markdown_names_states_in_words(doctor):
    shown = markdown(from_reports("mjcf", [("broken.json", doctor["doctor_broken_arm"])]))
    assert "| Geometry | **FAIL** |" in shown and "NOT_RUN" in shown and "N/A" in shown


# CLI, MCP and HTTP give the same matrix ----------------------------------------------------


def test_cli_mcp_and_http_give_the_same_matrix(doctor, tmp_path, monkeypatch, capsys):
    from fastapi.testclient import TestClient
    from rdsa.catalog import Catalog
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS, Context
    from rdsa.server import create_app

    inputs, outputs = tmp_path / "in", tmp_path / "out"
    inputs.mkdir()
    (outputs / "model").mkdir(parents=True)
    (outputs / "model" / "robot.xml").write_text("<mujoco/>")
    current = identify(outputs / "model").digest
    mjcf = verification("mjcf", {"mjcf_compile": "pass", "mjcf_poses": "pass"}, digest=current)
    reports = {"clean.json": doctor["doctor_clean_arm"], "mjcf.json": mjcf,
               "gate.json": gate({"tf": {"*": "pass"}, "mujoco": {"*": "pass"}}, jaw=True,
                                 digest=current)}
    for name, data in reports.items():
        (inputs / name).write_text(json.dumps(data))

    monkeypatch.chdir(inputs)
    source = doctor["doctor_clean_arm"]["input_digest"]
    assert main(["--target", "mjcf", *reports, "--artifact", str(outputs / "model"),
                 "--subject", source, "--format", "json"]) == 0
    cli = json.loads(capsys.readouterr().out)
    context = Context(load_catalog=lambda: None, inputs=inputs, outputs=outputs)
    answer = server.call(context, TOOLS["readiness_matrix"], {
        "target": "mjcf", "reports": list(reports), "artifact": "model", "subjects": [source]})
    mcp = answer.model_dump(mode="json", by_alias=True)
    assert mcp["status"] == "ok", mcp
    with TestClient(create_app(Catalog([], []))) as client:
        web = client.post("/api/readiness", json={
            "target": "mjcf", "reports": [{"label": k, "report": v} for k, v in reports.items()],
            "current": {"subjects": [current, source]}})
        foreign = client.post("/api/readiness", json={"target": "mjcf"},
                              headers={"origin": "https://elsewhere.example"})
        bad = client.post("/api/readiness", json={"target": "mjcf", "reports": [
            {"label": "x", "report": {"schema": "nope"}}]})
    assert web.status_code == 200, web.text
    assert foreign.status_code == 403 and bad.status_code == 400
    assert cli == mcp["result"] == web.json()
    assert cli["digest"] == from_reports("mjcf", reports.items(), (),
                                         {"subjects": [current, source]}).digest
    shown = {r["capability"]: r["status"] for r in cli["rows"]}
    assert shown["runtime"] == "pass" and shown["gripper.motion"] == "pass"
    assert shown["gripper.force"] == "not_run" and shown["contact"] == "not_run"


def test_the_mcp_tool_keeps_reports_inside_the_input_folder(tmp_path):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS, Context

    (tmp_path / "in").mkdir()
    (tmp_path / "secret.json").write_text("{}")
    (tmp_path / "in" / "broken.json").write_text("{not json")
    context = Context(load_catalog=lambda: None, inputs=tmp_path / "in")
    outside = server.call(context, TOOLS["readiness_matrix"], {
        "target": "mjcf", "reports": ["../secret.json"]}).model_dump(mode="json")
    broken = server.call(context, TOOLS["readiness_matrix"], {
        "target": "mjcf", "reports": ["broken.json"]}).model_dump(mode="json")
    missing = server.call(context, TOOLS["readiness_matrix"], {
        "target": "mjcf", "artifact": "model"}).model_dump(mode="json")
    assert outside["status"] != "ok" and outside["diagnostics"][0]["category"] == "policy"
    assert broken["diagnostics"][0]["code"] == "READINESS_REPORT_INVALID"
    assert missing["status"] != "ok"


def test_the_cli_refuses_unreadable_input(tmp_path, capsys):
    (tmp_path / "bad.json").write_text("{")
    assert main(["--target", "mjcf", str(tmp_path / "bad.json")]) == 2
    (tmp_path / "other.json").write_text('{"schema": "nope"}')
    assert main(["--target", "mjcf", str(tmp_path / "other.json")]) == 2
    assert "rdsa-readiness" in capsys.readouterr().err


def test_python_m_runs_the_cli(doctor, tmp_path):
    import subprocess

    (tmp_path / "clean.json").write_text(json.dumps(doctor["doctor_clean_arm"]))
    done = subprocess.run([sys.executable, "-m", "rdsa.readiness", "--target", "urdf",
                           str(tmp_path / "clean.json"), "--format", "markdown"],
                          capture_output=True, text=True, check=False,
                          cwd=Path(__file__).resolve().parents[1])
    assert done.returncode == 0, done.stderr
    assert "| Geometry | **PASS** |" in done.stdout



def test_the_web_app_fixture_is_what_the_server_sends():
    """frontend/src/__tests__/readinessMatrix.json: the matrices of the Doctor report the web
    app's tests use, as POST /api/readiness answers. RDSA_WRITE_CASES=1 writes it again."""
    import os

    folder = Path(__file__).resolve().parents[2] / "frontend" / "src" / "__tests__"
    doctor_report = json.loads((folder / "doctorReport.json").read_text())
    data = {target: from_reports(target, [("doctor-report.json", doctor_report)]).model_dump(
        mode="json", by_alias=True) for target in ("ros2_description", "mjcf")}
    fixture = folder / "readinessMatrix.json"
    if os.environ.get("RDSA_WRITE_CASES"):
        fixture.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    assert json.loads(fixture.read_text()) == data


# Real runtime gate reports of #316 -------------------------------------------------------

GATES = Path(__file__).resolve().parent / "fixtures" / "readiness"


def real_gate(name: str) -> dict[str, Any]:
    return json.loads((GATES / f"gate-{name}.json").read_text())


@pytest.mark.parametrize("name,target,expected", [
    ("ok", "mjcf", {"runtime": "unknown", "paired_runtime": "not_run",
                    "gripper.motion": "unknown"}),
    ("ok", "ros2_description", {"runtime": "not_run", "paired_runtime": "not_run",
                                "gripper.motion": "not_run"}),
    ("yaw", "mjcf", {"runtime": "fail", "paired_runtime": "fail"}),
    ("yaw", "ros2_description", {"paired_runtime": "fail"}),
])
def test_real_gate_reports(doctor, name, target, expected):
    """TF was withheld, so nothing about TF passes; MuJoCo's own checks pass without a fault,
    yet runtime stays unknown until the source's kinematics pass too."""
    matrix = from_reports(target, [("gate.json", real_gate(name))])
    assert {k: v for k, v in rows(matrix).items() if k in expected} == expected, text(matrix)
    with_kinematics = from_reports(target, [("clean.json", doctor["doctor_clean_arm"]),
                                            ("gate.json", real_gate(name))])
    if (name, target) == ("ok", "mjcf"):
        assert row(with_kinematics, "runtime").status == "pass"
        assert row(with_kinematics, "gripper.motion").status == "pass"


def test_a_real_gate_report_is_current_for_its_export_digest():
    """subject.artifacts names the export folder; MuJoCo's artifact is the folder inside it.
    Either one, as the current subject, keeps the evidence current."""
    data = real_gate("ok")
    exported = data["subject"]["artifacts"]["mjcf"]
    loaded = next(s for s in data["runtimes"] if s["runtime"] == "mujoco")["artifact"]["digest"]
    assert exported != loaded
    for current in (exported, loaded):
        matrix = from_reports("mjcf", [("gate.json", data)], current={"subjects": [current]})
        assert row(matrix, "runtime").freshness == "current"
    stale = from_reports("mjcf", [("gate.json", data)], current={"subjects": [OTHER]})
    assert row(stale, "runtime").freshness == "stale"


def test_a_report_that_names_no_bytes_or_options_is_unconfirmed():
    """#468: a report without enough identity is shown, explicitly unconfirmed, and never
    counted for the current bytes or options; it is not stale either, since nothing says it is
    about other ones."""
    data = verification("mjcf", {"mjcf_compile": "pass", "mjcf_poses": "pass"})
    data["subject"]["artifact"].pop("digest")
    data["producer"]["options_sha256"] = None
    matrix = from_reports("mjcf", [("old.json", data)], current=Current(
        subjects=(BYTES,), options_sha256={"mjcf": digest_of(OPTIONS)}))
    runtime = row(matrix, "runtime")
    assert runtime.status == "not_run" and runtime.freshness == "unconfirmed"
    found = [d for m in runtime.requirements for s in m.evidence for d in s.stale]
    assert {d.code for d in found} == {"REPORT_IDENTITY_UNKNOWN"}
    assert "bytes it checked" in found[0].message and "mjcf options" in found[0].message
    assert runtime.evidence == ()
    assert "UNCONFIRMED" in text(matrix)
    unasked = from_reports("mjcf", [("old.json", data)])
    assert row(unasked, "runtime").freshness == "unchecked"  # nothing current was given
