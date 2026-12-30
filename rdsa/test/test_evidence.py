"""VerificationReport and diagnostics (#236). Needs no ROS. Writes the examples in
schemas/examples/verification-report/ with RDSA_WRITE_CASES=1."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import (
    Recorder,
    Runtime,
    Subject,
    VerificationReport,
    applies_to,
    checks_from_manifest_v1,
    identify,
    inventory,
    inventory_digest,
    producer,
    redact,
    report,
)

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "schemas" / "examples" / "verification-report"
GENERATED = ("inventory", "urdf_parses", "one_tree", "meshes_present")
BUILD = (*GENERATED, "colcon_build")
JAZZY = Runtime(name="ros2", version="jazzy")
COLCON = Runtime(name="colcon", version="0.18.4")


@pytest.fixture
def package(tmp_path) -> Path:
    top = tmp_path / "ur10e_bringup"
    (top / "urdf").mkdir(parents=True)
    (top / "package.xml").write_text("<package/>\n")
    (top / "urdf" / "ur10e.urdf").write_text('<robot name="ur10e"/>\n')
    return top


def passed(*ids: str) -> list[Check]:
    return [Check(id=i, status="pass") for i in ids]


def make(level, checks, required, runtimes=(), package_identity=None, options=None):
    subject = Subject(artifact=package_identity or identify_fixed(), model_revision=None,
                      recipe_sha256="sha256:" + "1" * 64)
    return report(level, subject, producer("ros2_description", "jazzy", "rdsa.export/1",
                                           options or {"prefix": ""}),
                  checks, required, runtimes)


def identify_fixed():
    from rdsa.contracts.evidence import ArtifactIdentity

    return ArtifactIdentity(kind="directory", digest="sha256:" + "a" * 64, files=3, bytes=120)


def test_a_directory_is_named_by_its_canonical_inventory(package):
    first = identify(package)
    assert first.kind == "directory" and first.files == 2
    entries = inventory(package)
    assert [e.path for e in entries] == ["package.xml", "urdf/ur10e.urdf"]
    assert first.digest == inventory_digest(reversed(entries))  # order does not count
    # The same lines as rdsa.workspace.staging: "<sha256> <size> <path>\n".
    import hashlib
    lines = "".join(f"{e.sha256} {e.size} {e.path}\n" for e in entries)
    assert first.digest == "sha256:" + hashlib.sha256(lines.encode()).hexdigest()
    (package / "urdf" / "ur10e.urdf").write_text('<robot name="ur10x"/>\n')  # same size
    assert identify(package).digest != first.digest
    os.symlink(package / "package.xml", package / "link.xml")
    with pytest.raises(ValueError, match="link.xml"):
        identify(package)


def test_a_file_is_named_by_its_bytes(tmp_path):
    a, b = tmp_path / "a.zip", tmp_path / "b.zip"
    a.write_bytes(b"PK\x03\x04same")
    b.write_bytes(b"PK\x03\x04same")
    assert identify(a).digest == identify(b).digest  # the name does not count
    assert identify(a).kind == "file"


def test_every_required_check_must_pass():
    good = make("build", passed(*BUILD), BUILD, (JAZZY, COLCON))
    assert good.status == "pass" and good.blocking is None
    # A check that did not run never counts as success.
    missing = make("build", passed(*GENERATED), BUILD, (JAZZY,))
    assert missing.status == "not_run"
    assert missing.blocking and missing.blocking.code == "CHECK_NOT_RUN"
    # A failure wins over unknown and not_run, and is named first; the others are kept.
    mixed = make("build", [*passed("inventory", "urdf_parses"),
                           Check(id="meshes_present", status="unknown"),
                           Check(id="one_tree", status="fail", diagnostics=(Diagnostic(
                               code="URDF_NOT_ONE_TREE", message="two roots"),))], BUILD)
    assert mixed.status == "fail"
    assert mixed.blocking and mixed.blocking.code == "URDF_NOT_ONE_TREE"
    assert {c.id: c.status for c in mixed.checks}["meshes_present"] == "unknown"
    # A check that is not required does not decide it.
    extra = make("generated", [*passed(*GENERATED), Check(id="preview", status="fail")],
                 GENERATED)
    assert extra.status == "pass"


def test_a_report_does_not_hold_for_other_bytes_options_or_runtimes(package):
    made = producer("ros2_description", "jazzy", "rdsa.export/1", {"prefix": ""})
    old = report("build", Subject(artifact=identify(package)), made, passed(*BUILD), BUILD,
                 (JAZZY, COLCON))
    assert applies_to(old, identify(package), made, (JAZZY, COLCON)) == []
    (package / "package.xml").write_text("<package>\n")
    codes = [d.code for d in applies_to(old, identify(package), made)]
    assert codes == ["REPORT_STALE_BYTES"]
    other = producer("ros2_description", "jazzy", "rdsa.export/1", {"prefix": "left_"})
    humble = producer("ros2_description", "humble", "rdsa.export/1", {"prefix": ""})
    same = old.subject.artifact
    assert [d.code for d in applies_to(old, same, other)] == ["REPORT_PRODUCER_CHANGED"]
    assert [d.entity for d in applies_to(old, same, humble)] == ["target_version"]
    newer = Runtime(name="colcon", version="0.19.0")
    assert [d.code for d in applies_to(old, same, made, (JAZZY, newer))] == [
        "REPORT_RUNTIME_CHANGED"]
    forged = old.model_copy(update={"status": "pass", "level": "runtime"})
    assert "REPORT_TAMPERED" in [d.code for d in applies_to(forged, same, made)]


def test_an_agent_tells_input_from_environment_without_reading_english():
    assert Diagnostic(code="SPEC_MISSING_FRAME", message="…").category == "input"
    assert Diagnostic(code="GRIPPER_PAYLOAD_EXCEEDED", message="…").category == "input"
    assert Diagnostic(code="RUNTIME_UNAVAILABLE", message="…").category == "environment"
    assert Diagnostic(code="OUTPUT_EXISTS", message="…").category == "policy"
    assert Diagnostic(code="MESH_MISSING", message="…").category == "artifact"
    assert Diagnostic(code="RUNTIME_UNAVAILABLE", message="…", category="input").category \
        == "input"  # one that names its own keeps it


def test_evidence_survives_a_check_that_breaks():
    recorder = Recorder()
    recorder.run("inventory", lambda: ("pass", []))

    def broken():
        raise RuntimeError("parser crashed")

    recorder.run("urdf_parses", broken)
    recorder.run("one_tree", lambda: ("pass", []))
    statuses = [(c.id, c.status) for c in recorder.checks]
    assert statuses == [("inventory", "pass"), ("urdf_parses", "fail"), ("one_tree", "pass")]
    assert recorder.checks[1].diagnostics[0].code == "INTERNAL_CHECK_ERROR"
    assert "parser crashed" in (recorder.checks[1].diagnostics[0].evidence or "")


def test_secrets_and_the_home_folder_are_not_reported():
    env = {"HOME": "/home/shah", "GITHUB_TOKEN": "ghp_abcdefgh12345", "PATH": "/usr/bin"}
    text = "cloning with ghp_abcdefgh12345 into /home/shah/ws/src"
    assert redact(text, env) == "cloning with [redacted] into ~/ws/src"


def test_v1_checks_keep_their_null():
    checks = checks_from_manifest_v1({
        "one_tree_from_world": True, "all_meshes_exist": None,
        "unchecked_meshes": [{"link": "base", "kind": "visual",
                              "address": "https://example.com/base.dae"}]})
    assert [(c.id, c.status) for c in checks] == [("one_tree", "pass"),
                                                  ("meshes_present", "unknown")]
    assert checks[1].diagnostics[0].entity == "https://example.com/base.dae"
    assert checks[1].diagnostics[0].role == "visual mesh"
    assert [c.status for c in checks_from_manifest_v1({})] == ["not_run", "not_run"]
    assert checks_from_manifest_v1({"all_meshes_exist": False})[1].status == "fail"


def examples() -> dict[str, VerificationReport]:
    unavailable = Check(id="colcon_build", status="not_run", diagnostics=(Diagnostic(
        code="RUNTIME_UNAVAILABLE", entity="ros2", expected="jazzy", observed=None,
        message="ROS 2 Jazzy is not installed here, so the package was not built",
        next_action="Run verify_artifact at level build where ROS 2 Jazzy is installed."),))
    remote = checks_from_manifest_v1({
        "one_tree_from_world": True, "all_meshes_exist": None,
        "unchecked_meshes": [{"link": "tool", "kind": "visual",
                              "address": "https://example.com/tool.dae"}]})
    made = producer("ros2_description", "jazzy", "rdsa.export/1", {"prefix": ""})
    old = make("build", passed(*BUILD), BUILD, (JAZZY, COLCON))
    changed = old.subject.artifact.model_copy(update={"digest": "sha256:" + "b" * 64})
    stale = Check(id="identity", status="fail", diagnostics=tuple(applies_to(old, changed, made)))
    return {
        "generated-only": make("generated", passed(*GENERATED), GENERATED),
        "ros-build": old,
        "missing-runtime": make("build", [*passed(*GENERATED), unavailable], BUILD, (
            Runtime(name="ros2", version=None),)),
        "unchecked-remote-asset": make("generated", [*passed("inventory", "urdf_parses"),
                                                     *remote], GENERATED),
        "changed-file": make("build", [stale], ("identity", *BUILD), (JAZZY, COLCON),
                             package_identity=changed),
    }


def test_the_examples():
    found = examples()
    assert found["generated-only"].status == "pass"
    assert found["ros-build"].status == "pass"
    missing = found["missing-runtime"]
    assert missing.status == "not_run" and missing.blocking
    assert missing.blocking.category == "environment"
    assert found["unchecked-remote-asset"].status == "unknown"
    assert found["changed-file"].status == "fail"
    assert found["changed-file"].blocking and \
        found["changed-file"].blocking.code == "REPORT_STALE_BYTES"


@pytest.mark.parametrize("name", list(examples()) + ["schema"])
def test_the_published_files_are_current(name):
    if name == "schema":
        path = ROOT / "schemas" / "verification-report-1.schema.json"
        document = VerificationReport.model_json_schema(by_alias=True)
    else:
        path = EXAMPLES / f"{name}.json"
        document = examples()[name].model_dump(mode="json", by_alias=True)
    text = json.dumps(document, indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text
    if name != "schema":
        assert VerificationReport.model_validate_json(text) == examples()[name]
