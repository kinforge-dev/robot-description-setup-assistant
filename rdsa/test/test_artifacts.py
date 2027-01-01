"""export_model and verify_artifact (#245) without ROS: a test target that copies a mesh, a
verifier with a long level, and the stand-in URDF of test_resolve."""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from rdsa.cancel import stop_requested
from rdsa.contracts.diagnostics import Check, Diagnostic, DiagnosticError
from rdsa.mcp import server
from rdsa.mcp.tools import TOOLS, Context
from rdsa.service import Service
from rdsa.targets import ExportOutput, Options, Probe, Registry, Target, Verifier
from rdsa.workspace.handles import HandleRegistry
from test_resolve import DIGESTS, EXPANDED
from test_service import fake_expand, revision
from test_spec import REQUEST

VISUAL = "package://ur_description/meshes/ur10e/visual/base.dae"


class Files(Options):
    pass


class Hooks:
    """What the test target does while it writes, set by each test."""

    during: object = None
    fail_files: bool = False
    runtime_missing: bool = False


def export_files(job):
    (job.destination / "model.urdf").write_text(job.source.urdf)
    mesh = job.destination / "meshes" / "ur10e" / "visual" / "base.dae"
    mesh.parent.mkdir(parents=True)
    mesh.write_bytes(Hooks.mesh_bytes)  # type: ignore[attr-defined]
    if callable(Hooks.during):
        Hooks.during()
    return ExportOutput(files=("model.urdf", "meshes/ur10e/visual/base.dae"),
                        entry="model.urdf", assumptions=("a test target",))


def verify_files(path: Path, level: str, _options) -> list[Check]:
    if level == "long":
        stopped = stop_requested().wait(30)
        return [Check(id="long", status="pass" if not stopped else "unknown")]
    if Hooks.runtime_missing:
        return [Check(id="files", status="not_run", diagnostics=(Diagnostic(
            code="RUNTIME_MISSING", message="no runtime here"),))]
    ok = (path / "model.urdf").is_file() and not Hooks.fail_files
    return [Check(id="files", status="pass" if ok else "fail", diagnostics=() if ok else (
        Diagnostic(code="ARTIFACT_FILE_MISSING", message="model.urdf " + "x" * 5000),))]


def registry(with_verifier: bool = True) -> Registry:
    found = Registry()
    found.register(Target(
        id="files", format="files", title="test files", version="test/1", target_version="1",
        options=Files, support={"*": "preserved"}, export=export_files,
        verifier=Verifier(levels={"generated": ("files",), "long": ("long",),
                                  "build": ("files",)}, verify=verify_files,
                          probe=lambda _level: Probe(available=True)) if with_verifier
        else None))
    return found


@pytest.fixture
def digests():
    return dict(DIGESTS)


@pytest.fixture
def context(parts_catalog, digests, tmp_path) -> Context:
    import hashlib

    Hooks.during, Hooks.fail_files, Hooks.runtime_missing = None, False, False
    Hooks.mesh_bytes = b"visual mesh"  # type: ignore[attr-defined]
    digests[VISUAL] = hashlib.sha256(b"visual mesh").hexdigest()
    fresh = {"urdf": EXPANDED}
    service = Service(parts_catalog, expand=fake_expand, revision=revision,
                      expand_fresh=lambda _a: fresh["urdf"],
                      digests=lambda _urdf: dict(digests), installed=lambda _p: None,
                      targets=registry())
    (tmp_path / "in").mkdir()
    (tmp_path / "out").mkdir()
    found = Context(load_catalog=lambda: parts_catalog, registry=service.targets,
                    inputs=tmp_path / "in", outputs=tmp_path / "out", handles=HandleRegistry())
    found._service = service
    found.fresh = fresh  # type: ignore[attr-defined]
    return found


def call(context: Context, tool: str, **arguments):
    return server.call(context, TOOLS[tool], arguments)


def model(context: Context) -> str:
    answer = call(context, "resolve_assembly", spec=REQUEST)
    assert answer.status == "ok", answer.diagnostics
    return answer.result.handle


def staging_empty(context: Context) -> bool:
    staging = context.outputs / ".rdsa-staging"  # type: ignore[operator]
    return not staging.exists() or not any(staging.iterdir())


def test_export_then_verify(context):
    handle = model(context)
    revision_seen = call(context, "resolve_assembly", spec=REQUEST).result.model_revision
    written = call(context, "export_model", model=handle, target="files",
                   expected_revision=revision_seen)
    assert written.status == "ok", written.diagnostics
    result = written.result
    assert result.path.endswith("-files-" + revision_seen[:8])
    assert (context.outputs / result.path / "model.urdf").read_text() == EXPANDED
    assert {f.path for f in result.inventory} == {"model.urdf", "meshes/ur10e/visual/base.dae"}
    assert result.digest.startswith("sha256:") and not result.reused
    assert "not verified yet" in result.unresolved[-1]
    assert any(item.startswith("not checked: moments") for item in result.unresolved)
    report = call(context, "verify_artifact", artifact=result.artifact, level="generated")
    assert report.status == "ok"
    assert report.result.status == "pass"
    assert report.result.subject.artifact.digest == result.digest
    assert report.result.subject.model_revision == revision_seen
    again = call(context, "verify_artifact", artifact=result.artifact, level="generated")
    assert again.result is not report.result  # a new report for each attempt


def test_the_same_request_is_the_same_artifact_and_names_are_never_reused(context):
    handle = model(context)
    first = call(context, "export_model", model=handle, target="files", output_name="cell")
    second = call(context, "export_model", model=handle, target="files", output_name="cell")
    assert second.result.reused and second.result.artifact == first.result.artifact
    other = call(context, "export_model", model=handle, target="files", output_name="cell",
                 options={})
    assert other.result.reused  # same request in other words
    (context.outputs / "taken").mkdir()
    taken = call(context, "export_model", model=handle, target="files", output_name="taken")
    assert (taken.status, taken.diagnostics[0].code) == ("blocked", "OUTPUT_EXISTS")
    assert not any((context.outputs / "taken").iterdir())


def test_a_changed_mesh_after_preview_is_refused(context, digests):
    handle = model(context)
    digests[VISUAL] = "f" * 64
    refused = call(context, "export_model", model=handle, target="files")
    assert refused.status == "blocked" and refused.diagnostics[0].code == "HANDLE_STALE"
    assert [p.name for p in context.outputs.iterdir() if p.name != ".rdsa-staging"] == []


def test_a_changed_included_macro_is_a_revision_conflict(context):
    handle = model(context)
    # Same length, other bytes: what a size-and-time cache would miss.
    context.fresh["urdf"] = EXPANDED.replace('0.1807', '0.1808')  # type: ignore[attr-defined]
    refused = call(context, "export_model", model=handle, target="files")
    assert refused.diagnostics[0].code == "REVISION_CONFLICT"
    assert refused.status == "blocked"


def test_a_wrong_expected_revision(context):
    refused = call(context, "export_model", model=model(context), target="files",
                   expected_revision="0" * 16)
    assert refused.diagnostics[0].code == "REVISION_CONFLICT"


def test_a_change_during_staging_publishes_nothing(context, digests):
    handle = model(context)

    def change():
        digests[VISUAL] = "e" * 64
    Hooks.during = change
    refused = call(context, "export_model", model=handle, target="files", output_name="x")
    assert refused.diagnostics[0].code == "HANDLE_STALE"
    assert not (context.outputs / "x").exists() and staging_empty(context)


def test_a_staged_copy_that_differs_publishes_nothing(context):
    handle = model(context)
    Hooks.mesh_bytes = b"other mesh!"  # type: ignore[attr-defined]
    refused = call(context, "export_model", model=handle, target="files", output_name="x")
    assert refused.diagnostics[0].code == "REVISION_CONFLICT"
    assert refused.diagnostics[0].role == "mesh"
    assert not (context.outputs / "x").exists() and staging_empty(context)


def test_cancel_cleans_up_and_keeps_earlier_artifacts(context):
    handle = model(context)
    kept = call(context, "export_model", model=handle, target="files", output_name="kept")
    stop = threading.Event()
    Hooks.during = stop.set

    from rdsa.cancel import run_with_stop

    cancelled = run_with_stop(stop, lambda: call(context, "export_model", model=handle,
                                                 target="files", output_name="cancelled"))
    assert cancelled.diagnostics[0].code == "JOB_CANCELLED"
    assert not (context.outputs / "cancelled").exists() and staging_empty(context)
    Hooks.during = None
    check = call(context, "verify_artifact", artifact=kept.result.artifact, level="generated")
    assert check.result.status == "pass"
    # a long verification, cancelled: no report
    stop = threading.Event()
    timer = threading.Timer(0.2, stop.set)
    timer.start()
    stopped = run_with_stop(stop, lambda: call(context, "verify_artifact",
                                               artifact=kept.result.artifact, level="long"))
    assert stopped.diagnostics[0].code == "JOB_CANCELLED"


def test_verification_outcomes(context):
    written = call(context, "export_model", model=model(context), target="files").result
    Hooks.runtime_missing = True
    missing = call(context, "verify_artifact", artifact=written.artifact, level="generated")
    assert missing.result.status == "not_run"
    Hooks.runtime_missing, Hooks.fail_files = False, True
    failed = call(context, "verify_artifact", artifact=written.artifact, level="generated")
    assert failed.result.status == "fail" and failed.diagnostics
    # What a client gets must match the tool's output schema: the report's "schema" field is
    # an alias, so the answer is written by alias, as the schema is.
    jsonschema = pytest.importorskip("jsonschema")
    listing = server._listing(TOOLS["verify_artifact"])
    sent = server._result(failed).structured_content
    jsonschema.validate(sent, listing.output_schema)
    assert sent["result"]["schema"] == "rdsa.verification-report"
    assert len(failed.result.checks[0].diagnostics[0].message) <= 1000  # bounded
    # building needs the operator's --allow-build (#322), fetching also allow_network
    build = call(context, "verify_artifact", artifact=written.artifact, level="build")
    assert build.diagnostics[0].code == "OPERATION_NOT_ALLOWED"
    context.privacy.execution = True
    network = call(context, "verify_artifact", artifact=written.artifact, level="build")
    assert network.diagnostics[0].code == "NETWORK_NOT_ALLOWED"
    context.privacy.execution = False
    unknown_level = call(context, "verify_artifact", artifact=written.artifact, level="sim")
    assert unknown_level.diagnostics[0].code == "ARGUMENT_INVALID"
    Hooks.fail_files = False
    (context.outputs / written.path / "model.urdf").write_text("changed")
    changed = call(context, "verify_artifact", artifact=written.artifact, level="generated")
    assert changed.diagnostics[0].code == "ARTIFACT_CHANGED"
    assert changed.result is None  # earlier success is not carried over


def test_a_target_without_verifier(context):
    context.service().targets = registry(with_verifier=False)
    written = call(context, "export_model", model=model(context), target="files").result
    refused = call(context, "verify_artifact", artifact=written.artifact, level="generated")
    assert refused.diagnostics[0].code == "VERIFIER_MISSING"


def test_after_a_restart_only_path_and_digest_work(context, parts_catalog):
    written = call(context, "export_model", model=model(context), target="files").result
    restarted = Context(load_catalog=lambda: parts_catalog, registry=context.registry,
                        inputs=context.inputs, outputs=context.outputs)
    restarted._service = context.service()
    old = call(restarted, "verify_artifact", artifact=written.artifact, level="generated")
    assert old.diagnostics[0].code == "HANDLE_UNKNOWN"
    fresh = call(restarted, "verify_artifact", path=written.path, target="files",
                 expected_digest=written.digest, level="generated")
    assert fresh.result.status == "pass"
    assert fresh.result.subject.artifact.digest == written.digest
    wrong = call(restarted, "verify_artifact", path=written.path, target="files",
                 expected_digest="sha256:" + "0" * 64, level="generated")
    assert wrong.diagnostics[0].code == "ARTIFACT_CHANGED" and wrong.result is None
    nowhere = call(restarted, "verify_artifact", path="../etc", target="files",
                   expected_digest=written.digest, level="generated")
    assert nowhere.status in ("blocked", "error")
    neither = call(restarted, "verify_artifact", level="generated")
    assert neither.diagnostics[0].code == "ARGUMENT_INVALID"


def test_read_only_server_exports_nothing(context):
    handle = model(context)
    context.outputs = None
    refused = call(context, "export_model", model=handle, target="files")
    assert refused.diagnostics[0].code == "WORKSPACE_READ_ONLY"


def test_listing_names_the_side_effects():
    listing = {t.name: server._listing(t) for t in TOOLS.values()}
    assert listing["export_model"].description.startswith("WRITES")
    assert listing["export_model"].annotations.read_only_hint is False
    assert "allow_network" in listing["verify_artifact"].description
    assert json.dumps(listing["verify_artifact"].output_schema)
    with pytest.raises(DiagnosticError):
        registry().get("nope")


def _artifacts(context: Context) -> list[str]:
    return sorted(p.name for p in context.outputs.iterdir() if p.name != ".rdsa-staging")


def test_a_wrong_expected_revision_is_refused_after_an_export_too(context):
    """#447: the precondition runs before the reuse of an earlier export."""
    handle = model(context)
    revision_seen = call(context, "resolve_assembly", spec=REQUEST).result.model_revision
    cold = call(context, "export_model", model=handle, target="files", output_name="bundle",
                expected_revision="bogus")
    assert (cold.status, cold.diagnostics[0].code) == ("blocked", "REVISION_CONFLICT")
    assert _artifacts(context) == []
    written = call(context, "export_model", model=handle, target="files", output_name="bundle",
                   expected_revision=revision_seen)
    assert written.status == "ok" and not written.result.reused
    warm = call(context, "export_model", model=handle, target="files", output_name="bundle",
                expected_revision="bogus")
    assert (warm.status, warm.diagnostics[0].code) == ("blocked", "REVISION_CONFLICT")
    assert warm.result is None
    seen = [(d.code, d.expected, d.observed, d.path) for d in (cold.diagnostics[0],
                                                              warm.diagnostics[0])]
    assert seen[0] == seen[1] == ("REVISION_CONFLICT", "bogus", revision_seen,
                                  "expected_revision")
    retry = call(context, "export_model", model=handle, target="files", output_name="bundle",
                 expected_revision=revision_seen)
    assert retry.result.reused
    assert (retry.result.artifact, retry.result.digest) == (written.result.artifact,
                                                            written.result.digest)
    omitted = call(context, "export_model", model=handle, target="files", output_name="bundle")
    assert omitted.result.reused  # no expected revision: the handle's revision is taken
    assert _artifacts(context) == ["bundle"]


def test_assertions_beside_a_handle_must_match_its_artifact(context):
    """#448: a handle with another target, digest, path or options is refused, before any
    verifier runs; the handle alone, and matching assertions, still verify."""
    written = call(context, "export_model", model=model(context), target="files").result
    ran = []
    original = context.service().targets.get("files").verifier.verify

    def counting(*args):
        ran.append(args)
        return original(*args)
    import dataclasses

    target = context.service().targets.get("files")
    context.service().targets._targets["files"] = dataclasses.replace(
        target, verifier=dataclasses.replace(target.verifier, verify=counting))
    alone = call(context, "verify_artifact", artifact=written.artifact, level="generated")
    assert alone.result.status == "pass" and len(ran) == 1
    zero = "sha256:" + "0" * 64
    for extra, field in (({"target": "mjcf"}, "target"), ({"expected_digest": zero},
                                                           "expected_digest"),
                         ({"path": "elsewhere"}, "path"), ({"options": {"x": 1}}, "options")):
        refused = call(context, "verify_artifact", artifact=written.artifact,
                       level="generated", **extra)
        assert refused.status == "blocked" and refused.result is None, extra
        assert [(d.code, d.path) for d in refused.diagnostics] == [("ARGUMENT_CONFLICT", field)]
    together = call(context, "verify_artifact", artifact=written.artifact, level="generated",
                    target="mjcf", expected_digest=zero)
    assert sorted(d.path for d in together.diagnostics) == ["expected_digest", "target"]
    assert len(ran) == 1  # no refused request reached the verifier
    matching = call(context, "verify_artifact", artifact=written.artifact, level="generated",
                    target="files", expected_digest=written.digest, path=written.path,
                    options={})
    assert matching.result.status == "pass" and len(ran) == 2
    partial = call(context, "verify_artifact", path=written.path, level="generated")
    assert sorted(d.path for d in partial.diagnostics) == ["expected_digest", "target"]
    assert all(d.code == "ARGUMENT_INVALID" for d in partial.diagnostics)
    assert len(ran) == 2


def test_a_job_with_a_conflicting_target_is_refused_before_it_starts(context):
    """#448: start_verification_job takes the same input and the same rule."""
    import rdsa.mcp.jobs  # noqa: F401  (registers the job tools)

    written = call(context, "export_model", model=model(context), target="files").result
    refused = call(context, "start_verification_job", artifact=written.artifact,
                   level="generated", target="mjcf")
    assert [(d.code, d.path) for d in refused.diagnostics] == [("ARGUMENT_CONFLICT", "target")]
    assert context.jobs is None


def test_staged_meshes_that_share_a_relative_path(tmp_path):
    """#453: arm/meshes/base.stl and wrist/meshes/base.stl are two meshes, not one."""
    from local_fixtures import stl
    from rdsa.contracts.evidence import sha256_file
    from rdsa.service.artifacts import staged_meshes

    arm = tmp_path / "meshes" / "arm" / "meshes" / "base.stl"
    wrist = tmp_path / "meshes" / "wrist" / "meshes" / "base.stl"
    for file, size in ((arm, (100, 10, 10)), (wrist, (30, 10, 10))):
        file.parent.mkdir(parents=True)
        file.write_bytes(stl(*size))
    snapshot = {"package://arm/meshes/base.stl": sha256_file(arm),
                "package://wrist/meshes/base.stl": sha256_file(wrist)}
    assert staged_meshes(tmp_path, snapshot) == []
    staged = {"package://arm/meshes/base.stl": "meshes/arm/meshes/base.stl",
              "package://wrist/meshes/base.stl": "meshes/wrist/meshes/base.stl"}
    assert staged_meshes(tmp_path, snapshot, staged) == []
    wrist.write_bytes(stl(31, 10, 10))
    for found in (staged_meshes(tmp_path, snapshot), staged_meshes(tmp_path, snapshot, staged)):
        assert [(d.code, d.entity) for d in found] == [
            ("REVISION_CONFLICT", "package://wrist/meshes/base.stl")]
    wrist.unlink()
    missing = staged_meshes(tmp_path, snapshot, staged)
    assert [(d.code, d.entity) for d in missing] == [
        ("EXPORT_INCOMPLETE", "package://wrist/meshes/base.stl")]
    assert missing[0].next_action


def test_a_bundle_of_two_packages_with_the_same_relative_mesh(tmp_path):
    """#453, exporter and check together: the urdf_bundle target declares where it copied each
    mesh, so the check compares each copy with its own source."""
    from types import SimpleNamespace

    from local_fixtures import stl
    from rdsa.contracts.evidence import sha256_file
    from rdsa.export.portable import License
    from rdsa.service.artifacts import staged_meshes
    from rdsa.targets import ExportJob
    from rdsa.targets.portable import BundleOptions, export_bundle

    sources = {}
    for package, size in (("arm", (100, 10, 10)), ("wrist", (30, 10, 10))):
        file = tmp_path / "src" / package / "meshes" / "base.stl"
        file.parent.mkdir(parents=True)
        file.write_bytes(stl(*size))
        sources[package] = file
    urdf = ('<robot name="cell">' + "".join(
        f'<link name="{p}"><visual><geometry><mesh filename="package://{p}/meshes/base.stl"/>'
        f'</geometry></visual></link>' for p in sources) + "</robot>")
    snapshot = {f"package://{p}/meshes/base.stl": sha256_file(f) for p, f in sources.items()}
    source = SimpleNamespace(
        urdf=urdf, assembly=None, revision=None,
        resolve=lambda package, relative: tmp_path / "src" / package / relative,
        licenses=lambda _package, _file: License(True, "test"))
    model = SimpleNamespace(name="cell", links=())

    def run(folder):
        folder.mkdir()
        output = export_bundle(ExportJob(model=model, options=BundleOptions(),  # type: ignore
                                         destination=folder, source=source))
        return output, staged_meshes(folder, snapshot, output.staged)

    output, found = run(tmp_path / "out")
    assert found == []
    assert output.staged == {f"package://{p}/meshes/base.stl": f"cell/meshes/{p}/meshes/base.stl"
                             for p in sources}
    copy = tmp_path / "out" / "cell" / "meshes" / "wrist" / "meshes" / "base.stl"
    copy.write_bytes(stl(31, 10, 10))
    assert [d.entity for d in staged_meshes(tmp_path / "out", snapshot, output.staged)] == [
        "package://wrist/meshes/base.stl"]


# #468: identity before reuse ------------------------------------------------------------------


def test_a_changed_earlier_export_is_refused_and_a_removed_one_is_written_again(context):
    """Warm cache: the same request returns the earlier artifact only while its bytes are the
    recorded ones. Changed bytes are ARTIFACT_CHANGED, never a reuse and never an overwrite; a
    removed folder is a new export."""
    import shutil

    handle = model(context)
    first = call(context, "export_model", model=handle, target="files", output_name="cell")
    folder = context.outputs / first.result.path
    (folder / "model.urdf").write_text("<robot name='edited'/>")
    changed = call(context, "export_model", model=handle, target="files", output_name="cell")
    assert changed.status != "ok" and changed.result is None
    assert [d.code for d in changed.diagnostics] == ["ARTIFACT_CHANGED"]
    assert changed.diagnostics[0].expected == first.result.digest
    assert (folder / "model.urdf").read_text() == "<robot name='edited'/>"  # left as it is
    report = call(context, "verify_artifact", artifact=first.result.artifact, level="generated")
    assert report.diagnostics[0].code == "ARTIFACT_CHANGED"  # nor verified as the export
    shutil.rmtree(folder)
    again = call(context, "export_model", model=handle, target="files", output_name="cell")
    assert again.status == "ok" and not again.result.reused
    assert again.result.digest == first.result.digest  # the same request, the same bytes


def test_a_cold_cache_never_reuses_and_a_taken_path_is_not_a_repeat(context, parts_catalog):
    """Cold cache: another session has no earlier request, so the folder of an export it did
    not make is an occupied path (OUTPUT_EXISTS), not the same artifact."""
    written = call(context, "export_model", model=model(context), target="files",
                   output_name="cell").result
    restarted = Context(load_catalog=lambda: parts_catalog, registry=context.registry,
                        inputs=context.inputs, outputs=context.outputs)
    restarted._service = context.service()
    taken = call(restarted, "export_model", model=model(restarted), target="files",
                 output_name="cell")
    assert [d.code for d in taken.diagnostics] == ["OUTPUT_EXISTS"]
    kept = call(restarted, "verify_artifact", path=written.path, target="files",
                expected_digest=written.digest, level="generated")
    assert kept.result.status == "pass"  # verified after the restart without any handle


def test_the_export_request_binds_the_exporter_and_the_normalized_options(context):
    """A changed exporter or target version is another request; options in other words are
    the same one (the target normalizes them first)."""
    from rdsa.service.artifacts import ExportInput, request_key

    resolution = context.resolution(model(context))
    asked = ExportInput(model="m", target="files")
    same = request_key(resolution, asked, "cell", registry())
    assert same == request_key(resolution, asked.model_copy(update={"options": {}}), "cell",
                               registry())
    from dataclasses import replace

    from rdsa.targets import Registry

    for change in ({"version": "test/2"}, {"target_version": "2"}):
        other = Registry()
        other.register(replace(registry().get("files"), **change))
        assert request_key(resolution, asked, "cell", other) != same, change


def test_which_earlier_reports_still_apply_after_one_change(context):
    """One change at a time: options, exporter, runtime version, bytes. Each invalidation
    names what changed; a report the change does not touch still applies."""
    from rdsa.contracts.evidence import Runtime, _binding, applies_to, identify, producer

    written = call(context, "export_model", model=model(context), target="files").result
    verified = call(context, "verify_artifact", artifact=written.artifact,
                    level="generated").result
    ran = (Runtime(name="mujoco", version="3.3.0"),)  # as if a runtime had run
    old = verified.model_copy(update={"runtimes": ran, "binding": _binding(
        verified.level, verified.subject, verified.producer, ran)})
    path = context.outputs / written.path
    made = old.producer
    now = identify(path)
    assert applies_to(old, now, made, old.runtimes) == []
    options = producer(made.target, made.target_version, made.exporter, {"scale": 2})
    exporter = producer(made.target, made.target_version, "test/2", made.options)
    runtime = (Runtime(name="mujoco", version="3.4.0"),)

    def codes(*args):
        return [(d.code, d.entity) for d in applies_to(old, *args)]

    assert codes(now, options, old.runtimes) == [("REPORT_PRODUCER_CHANGED", "options_sha256")]
    assert codes(now, exporter, old.runtimes) == [("REPORT_PRODUCER_CHANGED", "exporter")]
    assert codes(now, made, runtime) == [("REPORT_RUNTIME_CHANGED", "mujoco")]
    (path / "model.urdf").write_text("<robot name='edited'/>")
    assert codes(identify(path), made, old.runtimes) == [("REPORT_STALE_BYTES", "artifact")]
