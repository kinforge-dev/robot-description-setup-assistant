"""Verification jobs outside the asking process (#269): a CPU verifier run out of process and in
process, fake runners for late answers, retries, outages and cancellation, the approval of
remote runners, and the MCP tools over a real stdio client."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from conftest import with_path
from rdsa.contracts.evidence import identify, producer
from rdsa.jobs import (
    Approvals,
    ContainerRunner,
    ExternalRunner,
    JobManager,
    LocalRunner,
    manager_from,
    new_job_id,
)
from rdsa.jobs.contract import MAX_RESPONSE_BYTES, JobRequest, JobResponse, RunnerInfo
from rdsa.jobs.runners import JobFailure, run_process
from rdsa.jobs.worker import run as run_worker
from rdsa.service.artifacts import Artifact, verify
from test_artifacts import Files, registry

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CATALOG = ROOT.parent / "rdsa_parts" / "catalog.yaml"
TEST_REGISTRY = "test_artifacts:registry"


def registry_env() -> dict[str, str]:
    env = with_path(ROOT)
    env["PYTHONPATH"] = f"{HERE}:{env['PYTHONPATH']}"
    return env


@pytest.fixture
def artifact(tmp_path) -> Path:
    folder = tmp_path / "out" / "cell-files"
    (folder / "meshes").mkdir(parents=True)
    (folder / "model.urdf").write_text("<robot name='cell'/>")
    (folder / "meshes" / "base.dae").write_bytes(b"mesh")
    return folder


def request(path: Path, **change) -> JobRequest:
    data = {"job_id": new_job_id(), "artifact_digest": identify(path).digest,
            "artifact_path": str(path), "target": "files", "level": "generated",
            "model_revision": "rev1", "timeout_s": 60.0}
    data.update(change)
    return JobRequest.model_validate(data)


def local() -> LocalRunner:
    return LocalRunner(registry=TEST_REGISTRY, env=registry_env())


# One CPU verifier, out of process and in process -------------------------------------------------

def test_the_out_of_process_report_is_the_in_process_one(artifact):
    jobs = JobManager([local()])
    job = request(artifact)
    jobs.submit(job)
    state = jobs.wait(job.job_id, 60)
    assert state.status == "done", state.diagnostics
    assert state.attempts == 1 and state.report.status == "pass"
    identity = identify(artifact)
    made_by = producer("files", "1", "test/1", Files().model_dump(mode="json"))
    here = verify(registry(), Artifact(
        path=artifact, relative=artifact.name, target="files", options=Files(),
        made_by=made_by, identity=identity, model_revision="rev1", recipe_sha256=None,
        assets_sha256=None, request="in-process"), "generated", False)
    assert state.report == here  # the same checks, subject, producer and binding
    assert state.report.binding == here.binding


def test_the_worker_refuses_other_bytes(artifact):
    job = request(artifact, artifact_digest="sha256:" + "0" * 64)
    answer = run_worker(job, registry())
    assert answer.error.code == "JOB_INPUT_REJECTED" and answer.report is None
    missing = run_worker(request(artifact, artifact_path=str(artifact / "nothing")), registry())
    assert missing.error.code == "JOB_INPUT_REJECTED"
    level = run_worker(request(artifact, level="nonsense"), registry())
    assert level.error.code == "JOB_INPUT_REJECTED" and level.error.observed == \
        "ARGUMENT_INVALID"


def test_the_worker_process_answers_bad_requests_in_json():
    process = subprocess.run([sys.executable, "-m", "rdsa.jobs.worker"], input='{"job_id": 1}',
                             capture_output=True, text=True, cwd=ROOT, env=with_path(ROOT),
                             check=False)
    assert process.returncode == 2
    assert json.loads(process.stdout)["error"]["code"] == "JOB_INPUT_REJECTED"


# Fake runners -----------------------------------------------------------------------------------

class Fake:
    """A runner that answers as told: after a gate opens, with a wrong id, by failing..."""

    kind, remote = "local", False

    def __init__(self, id: str = "local", answers=(), available: bool = True,
                 capabilities=("cpu",), ignore_stop: bool = False) -> None:
        self.id = id
        self.answers = list(answers)
        self.available = available
        self.capabilities = capabilities
        self.ignore_stop = ignore_stop
        self.gate = threading.Event()
        self.calls = 0
        self.stopped = False

    def probe(self) -> RunnerInfo:
        return RunnerInfo(id=self.id, kind="local", available=self.available,
                          capabilities=self.capabilities)

    def run(self, job: JobRequest, stop: threading.Event) -> bytes:
        self.calls += 1
        answer = self.answers.pop(0) if self.answers else "ok"
        if answer == "wait":
            while not self.gate.wait(0.01):
                if stop.is_set() and not self.ignore_stop:
                    self.stopped = True
                    raise JobFailure("JOB_CANCELLED", "stopped")
            answer = "ok"
        if answer == "infra":
            raise JobFailure("JOB_INFRASTRUCTURE_ERROR", "the machine went away")
        found = run_worker(job, registry())
        if answer == "wrong_id":
            found = found.model_copy(update={"job_id": new_job_id()})
        if answer == "wrong_digest":
            found = found.model_copy(update={"artifact_digest": "sha256:" + "1" * 64})
        if answer == "wrong_subject":
            report = found.report
            subject = report.subject.model_copy(update={"artifact": report.subject.artifact
                                                        .model_copy(update={"digest":
                                                                            "sha256:" + "2" * 64})})
            found = found.model_copy(update={"report": report.model_copy(
                update={"subject": subject})})
        if answer == "garbage":
            return b"not json"
        return found.model_dump_json(by_alias=True).encode()


def test_a_late_answer_after_a_cancel_verifies_nothing(artifact):
    fake = Fake(answers=["wait"], ignore_stop=True)
    jobs = JobManager([fake])
    job = request(artifact)
    assert jobs.submit(job).status == "running"
    state = jobs.cancel(job.job_id)
    assert state.status == "cancelled" and state.report is None
    fake.gate.set()  # the worker answers anyway
    jobs._jobs[job.job_id].thread.join(5)
    state = jobs.status(job.job_id)
    assert state.status == "cancelled" and state.report is None
    assert state.late_results_discarded == 1


def test_a_cancelled_runner_stops(artifact):
    fake = Fake(answers=["wait"])
    jobs = JobManager([fake])
    job = request(artifact)
    jobs.submit(job)
    assert jobs.cancel(job.job_id).status == "cancelled"
    assert fake.stopped


@pytest.mark.parametrize("answer, path", [("wrong_id", "job_id"),
                                          ("wrong_digest", "artifact_digest"),
                                          ("wrong_subject", "report.subject.artifact.digest"),
                                          ("garbage", None)])
def test_an_answer_for_other_bytes_or_jobs_is_refused(artifact, answer, path):
    jobs = JobManager([Fake(answers=[answer])])
    job = request(artifact)
    jobs.submit(job)
    state = jobs.wait(job.job_id, 10)
    assert state.status == "rejected" and state.report is None
    assert state.diagnostics[0].code == "JOB_RESULT_MISMATCH"
    assert state.diagnostics[0].path == path


def test_infrastructure_errors_are_retried_a_limited_number_of_times(artifact):
    flaky = Fake(answers=["infra", "ok"])
    jobs = JobManager([flaky], max_retries=1)
    job = request(artifact)
    jobs.submit(job)
    assert jobs.wait(job.job_id, 10).status == "done"
    assert jobs.status(job.job_id).attempts == 2
    down = Fake(answers=["infra", "infra", "infra"])
    jobs = JobManager([down], max_retries=1)
    job = request(artifact)
    jobs.submit(job)
    state = jobs.wait(job.job_id, 10)
    assert (state.status, state.attempts, down.calls) == ("failed", 2, 2)
    assert state.diagnostics[0].code == "JOB_INFRASTRUCTURE_ERROR"


def test_an_outage_or_missing_hardware_is_not_run(artifact):
    out = Fake(available=False)
    jobs = JobManager([out])
    state = jobs.submit(request(artifact))
    assert state.status == "not_run" and out.calls == 0 and state.report is None
    jobs = JobManager([Fake()])
    state = jobs.submit(request(artifact, capabilities=("gpu",)))
    assert state.status == "not_run"
    assert (state.diagnostics[0].code, state.diagnostics[0].category) == \
        ("JOB_HARDWARE_UNAVAILABLE", "environment")
    state = jobs.submit(request(artifact, resources={"gpu": True}))
    assert state.status == "not_run"


def test_a_runner_that_ignores_its_timeout_is_timed_out_here(artifact):
    fake = Fake(answers=["wait"], ignore_stop=True)
    jobs = JobManager([fake], grace_s=0.0)
    job = request(artifact, timeout_s=0.2)
    jobs.submit(job)
    state = jobs.wait(job.job_id, 5)
    assert state.status == "timed_out" and state.diagnostics[0].code == "JOB_TIMEOUT"
    fake.gate.set()
    jobs._jobs[job.job_id].thread.join(5)
    assert jobs.status(job.job_id).late_results_discarded == 1
    assert jobs.status(job.job_id).report is None


def test_unknown_runners_and_jobs(artifact):
    from rdsa.contracts.diagnostics import DiagnosticError

    jobs = JobManager([Fake()])
    with pytest.raises(DiagnosticError) as unknown:
        jobs.submit(request(artifact), runner="gpu")
    assert unknown.value.diagnostics[0].code == "JOB_RUNNER_UNKNOWN"
    with pytest.raises(DiagnosticError) as missing:
        jobs.status("job_nothing_here")
    assert missing.value.diagnostics[0].code == "JOB_UNKNOWN"
    with pytest.raises(DiagnosticError) as invalid:
        jobs.submit({"artifact_digest": "md5:1", "artifact_path": "x", "target": "files",
                     "level": "generated"})
    assert invalid.value.diagnostics[0].code == "JOB_INPUT_REJECTED"


# Subprocesses: timeouts and cancels free what they hold ----------------------------------------

def workers() -> set[int]:
    found = subprocess.run(["pgrep", "-f", "rdsa.jobs.worker"], capture_output=True,
                           text=True, check=False).stdout.split()
    return {int(p) for p in found}


@pytest.mark.parametrize("how", ["timeout", "cancel"])
def test_a_stopped_worker_process_is_gone(artifact, how):
    before = workers()
    jobs = JobManager([local()], grace_s=30)
    job = request(artifact, level="long", timeout_s=1.0 if how == "timeout" else 60.0)
    jobs.submit(job)
    deadline = time.monotonic() + 10
    while not workers() - before and time.monotonic() < deadline:
        time.sleep(0.05)
    assert workers() - before, "the worker did not start"
    if how == "cancel":
        state = jobs.cancel(job.job_id)
    else:
        state = jobs.wait(job.job_id, 20)
    assert state.status == ("timed_out" if how == "timeout" else "cancelled")
    jobs._jobs[job.job_id].thread.join(10)
    assert not workers() - before  # the process group was stopped


def test_an_oversized_answer_is_refused_not_cut():
    with pytest.raises(JobFailure) as found:
        run_process([sys.executable, "-c", f"print('x' * {MAX_RESPONSE_BYTES + 10})"], b"",
                    30, threading.Event())
    assert found.value.code == "JOB_EVIDENCE_TOO_LARGE"
    with pytest.raises(JobFailure) as broken:
        run_process([sys.executable, "-c", "import sys; sys.exit(3)"], b"", 30,
                    threading.Event())
    assert broken.value.code == "JOB_INFRASTRUCTURE_ERROR"
    with pytest.raises(JobFailure) as absent:
        run_process(["/nonexistent/worker"], b"", 30, threading.Event())
    assert absent.value.code == "JOB_INFRASTRUCTURE_ERROR"


# Evidence --------------------------------------------------------------------------------------

def test_reports_are_kept_outside_the_artifact_and_deleted(artifact, tmp_path):
    evidence = tmp_path / "evidence"
    jobs = JobManager([Fake()], evidence_dir=evidence, retention=2)
    ids = []
    for _ in range(3):
        job = request(artifact)
        jobs.submit(job)
        assert jobs.wait(job.job_id, 10).status == "done"
        ids.append(job.job_id)
    assert sorted(p.stem for p in evidence.iterdir()) == sorted(ids[1:])  # retention
    kept = JobResponse.model_validate_json((evidence / f"{ids[2]}.json").read_text())
    assert kept.report == jobs.status(ids[2]).report
    assert identify(artifact).digest == kept.artifact_digest  # the artifact is untouched
    jobs.delete(ids[2])
    assert not (evidence / f"{ids[2]}.json").exists()


# Remote runners --------------------------------------------------------------------------------

class Remote:
    def __init__(self) -> None:
        self.sent: list[tuple[bytes, bytes]] = []

    def __call__(self, endpoint, request_json, bundle, timeout_s, stop) -> bytes:
        self.sent.append((request_json, bundle))
        job = JobRequest.model_validate_json(request_json)
        return JobResponse(job_id=job.job_id, artifact_digest=job.artifact_digest,
                           error=None, report=None).model_dump_json().encode()


def test_an_unapproved_remote_runner_receives_nothing(artifact):
    from rdsa.contracts.diagnostics import DiagnosticError

    send = Remote()
    gpu = ExternalRunner(id="gpu_lab", endpoint="https://gpu.example/jobs", send=send,
                         cost="about 2 USD per job")
    jobs = JobManager([LocalRunner(), gpu])
    assert jobs.default == "local"
    info = {r.id: r for r in jobs.runners()}
    assert info["gpu_lab"].needs_approval and info["gpu_lab"].remote
    assert info["local"].available and not info["local"].remote
    job = request(artifact, capabilities=("gpu",))
    with pytest.raises(DiagnosticError) as refused:
        jobs.submit(job, runner="gpu_lab")
    assert refused.value.diagnostics[0].code == "JOB_REMOTE_NOT_APPROVED"
    assert send.sent == []
    jobs.approvals.approve("gpu_lab", job.artifact_digest)
    jobs.submit(job, runner="gpu_lab")
    state = jobs.wait(job.job_id, 10)
    assert state.status == "rejected"  # the fake answers without a report
    (sent_request, bundle), = send.sent
    assert json.loads(sent_request)["artifact_path"] == "bundle.zip"
    names = zipfile.ZipFile(BytesIO(bundle)).namelist()
    assert sorted(names) == ["meshes/base.dae", "model.urdf"]  # the artifact only


def test_an_approval_is_for_one_artifact(artifact, tmp_path):
    from rdsa.contracts.diagnostics import DiagnosticError

    send = Remote()
    approvals = Approvals()
    approvals.approve("gpu_lab", "sha256:" + "9" * 64)
    jobs = JobManager([ExternalRunner(id="gpu_lab", endpoint="https://x", send=send)],
                      approvals=approvals)
    with pytest.raises(DiagnosticError):
        jobs.submit(request(artifact), runner="gpu_lab")
    assert send.sent == []


def test_configuration(tmp_path):
    config = {"max_retries": 0, "retention": 5, "evidence_dir": str(tmp_path / "ev"),
              "runners": [
                  {"id": "sim", "kind": "container", "image": "rdsa-sim:1", "gpu": False},
                  {"id": "isaac", "kind": "external", "endpoint": "https://isaac.example",
                   "runtime": "isaac-sim 5.1", "approved_digests": ["sha256:" + "a" * 64]}]}
    jobs = manager_from(config, send=Remote())
    assert [r.id for r in jobs.runners()] == ["local", "sim", "isaac"]
    assert ("isaac", "sha256:" + "a" * 64) in jobs.approvals
    assert (jobs.max_retries, jobs.retention) == (0, 5)
    with pytest.raises(ValueError):
        manager_from({"runners": [{"id": "x", "kind": "external"}]})
    with pytest.raises(ValueError):
        manager_from({"runners": [{"id": "x", "kind": "cloud"}]})
    assert [r.id for r in manager_from({}).runners()] == ["local"]  # nothing paid by default


def test_the_container_runner_command(artifact):
    runner = ContainerRunner(image="rdsa-sim:1", which=lambda _name: "/usr/bin/docker")
    assert runner.probe().available
    command = runner.command(request(artifact), "rdsa-job")
    assert ["--network", "none"] == command[command.index("--network"):][:2]
    assert f"type=bind,source={artifact},target=/job/{artifact.name},readonly" in command
    assert "--read-only" in command and "--gpus" not in command
    gpu = runner.command(request(artifact, resources={"gpu": True, "network": True}), "x")
    assert "--gpus" in gpu and gpu[gpu.index("--network") + 1] == "bridge"
    off = ContainerRunner(which=lambda _name: None).probe()
    assert not off.available
    assert {d.code for d in off.missing} == {"JOB_RUNNER_NOT_CONFIGURED",
                                             "RUNTIME_CONTAINER_UNAVAILABLE"}


# Over MCP ---------------------------------------------------------------------------------------

def test_mcp_serves_other_calls_while_a_job_runs(tmp_path):
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    outputs = tmp_path / "out"
    bundle = outputs / "bundle"
    bundle.mkdir(parents=True)
    (bundle / "model.urdf").write_text("<robot name='x'><link name='a'/></robot>")
    digest = identify(bundle).digest

    async def main():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "rdsa.mcp", "--catalog-file", str(CATALOG),
                                          "--output", str(outputs)],
            cwd=str(ROOT), env=with_path(ROOT))
        async with Client(params) as client:
            runners = await client.call_tool("list_runners", {})
            started = await client.call_tool("start_verification_job", {
                "path": "bundle", "expected_digest": digest, "target": "urdf_bundle",
                "level": "static"})
            meanwhile = await client.call_tool("get_capabilities", {})
            job_id = started.structured_content["result"]["job_id"]
            state = None
            for _ in range(200):
                state = await client.call_tool("job_status", {"job_id": job_id})
                if state.structured_content["result"]["status"] not in ("queued", "running"):
                    break
                await anyio.sleep(0.1)
            gpu = await client.call_tool("start_verification_job", {
                "path": "bundle", "expected_digest": digest, "target": "urdf_bundle",
                "level": "static", "capabilities": ["gpu"]})
            remote = await client.call_tool("start_verification_job", {
                "path": "bundle", "expected_digest": digest, "target": "urdf_bundle",
                "level": "static", "runner": "isaac"})
            cancelled = await client.call_tool("cancel_job", {"job_id": job_id})
            return runners, started, meanwhile, state, gpu, remote, cancelled

    runners, started, meanwhile, state, gpu, remote, cancelled = anyio.run(main)
    listed = runners.structured_content["result"]
    assert [r["id"] for r in listed["runners"]] == ["local"] and listed["default"] == "local"
    assert started.structured_content["result"]["status"] in ("queued", "running", "done")
    assert not meanwhile.is_error
    result = state.structured_content["result"]
    assert result["status"] == "done", result
    assert result["report"]["subject"]["artifact"]["digest"] == digest
    assert gpu.structured_content["result"]["status"] == "not_run"
    assert remote.is_error
    assert remote.structured_content["diagnostics"][0]["code"] == "JOB_RUNNER_UNKNOWN"
    assert cancelled.structured_content["result"]["status"] == "done"  # final stays final


# The HTTPS contract, without a network ------------------------------------------------------

class Response:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self, _limit: int) -> bytes:
        return self.body

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_the_https_contract(monkeypatch, artifact):
    import base64

    from rdsa.jobs import http

    job = request(artifact)
    sent = []

    def answer(req, timeout):
        sent.append(req)
        return Response(b'{"answer": 1}')

    monkeypatch.setattr(http.urllib.request, "urlopen", answer)
    assert http.post("https://gpu.example/jobs", job.model_dump_json().encode(), b"zip", 5,
                     threading.Event()) == b'{"answer": 1}'
    header = sent[0].get_header("Rdsa-job-request")
    assert JobRequest.model_validate_json(base64.urlsafe_b64decode(header)) == job
    assert sent[0].data == b"zip" and sent[0].get_method() == "POST"
    with pytest.raises(JobFailure) as plain:
        http.post("http://gpu.example", b"{}", b"", 5, threading.Event())
    assert plain.value.code == "JOB_INPUT_REJECTED"

    def broken(req, timeout):
        raise OSError("refused")
    monkeypatch.setattr(http.urllib.request, "urlopen", broken)
    with pytest.raises(JobFailure) as infra:
        http.post("https://gpu.example", job.model_dump_json().encode(), b"", 5,
                  threading.Event())
    assert infra.value.code == "JOB_INFRASTRUCTURE_ERROR"

    def slow(req, timeout):
        if req.get_method() == "DELETE":
            sent.append(req)
            return Response(b"")
        raise TimeoutError("late")
    monkeypatch.setattr(http.urllib.request, "urlopen", slow)
    with pytest.raises(JobFailure) as late:
        http.post("https://gpu.example", job.model_dump_json().encode(), b"", 5,
                  threading.Event())
    assert late.value.code == "JOB_TIMEOUT"

    gate = threading.Event()

    def hanging(req, timeout):
        if req.get_method() == "DELETE":
            sent.append(req)
            return Response(b"")
        gate.wait(5)
        return Response(b"")
    monkeypatch.setattr(http.urllib.request, "urlopen", hanging)
    stop = threading.Event()
    stop.set()
    with pytest.raises(JobFailure) as cancelled:
        http.post("https://gpu.example/jobs", job.model_dump_json().encode(), b"", 5, stop)
    gate.set()
    assert cancelled.value.code == "JOB_CANCELLED"
    assert sent[-1].get_method() == "DELETE" and sent[-1].full_url.endswith(job.job_id)


# The MCP tools in process ----------------------------------------------------------------------

def test_the_job_tools_in_process(parts_catalog, artifact):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS, Context

    context = Context(load_catalog=lambda: parts_catalog, registry=registry(),
                      outputs=artifact.parent, jobs=JobManager([Fake()]))

    def call(tool, **arguments):
        return server.call(context, TOOLS[tool], arguments)

    named = {"path": artifact.name, "expected_digest": identify(artifact).digest,
             "target": "files"}
    network = call("start_verification_job", level="build", **named)
    assert network.diagnostics[0].code == "NETWORK_NOT_ALLOWED"
    started = call("start_verification_job", level="generated", **named)
    assert started.status == "ok", started.diagnostics
    job_id = started.result.job_id
    context.jobs.wait(job_id, 10)
    done = call("job_status", job_id=job_id)
    assert done.result.status == "done" and "generated pass" in done.summary
    assert done.result.report.subject.artifact.digest == named["expected_digest"]
    assert call("cancel_job", job_id=job_id).result.status == "done"
    assert call("job_status", job_id="job_unknown_1").diagnostics[0].code == "JOB_UNKNOWN"
    runners = call("list_runners")
    assert runners.result.default == "local" and "available" in runners.summary
    assert "list_runners" in TOOLS and "start_verification_job" in TOOLS


@pytest.mark.parametrize("name, model", [("job-request-1", JobRequest),
                                         ("job-response-1", JobResponse)])
def test_the_published_job_schemas_are_current(name, model):
    import os

    path = ROOT.parent / "schemas" / f"{name}.schema.json"
    document = model.model_json_schema(by_alias=True)
    document["$id"] = f"https://github.com/sshaizkhan/robot-description-setup-assistant/" \
        f"schemas/{name}.schema.json"
    document["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    text = json.dumps(document, indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text
    docs = (ROOT.parent / "docs" / "jobs.md").read_text(encoding="utf-8")
    assert f"schemas/{name}.schema.json" in docs


def test_bytes_changed_after_submission_never_verify_the_current_artifact(parts_catalog,
                                                                          artifact):
    """#468: the job carries the digest it was submitted with. Bytes changed before the worker
    reads them are refused; bytes changed after it answered keep the report, which holds for
    the bytes it verified only, and job_status says so. The readiness matrix of the current
    bytes then counts that report as stale."""
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS, Context
    from rdsa.readiness import Current
    from rdsa.readiness.evidence import read
    from rdsa.readiness.matrix import _freshness

    runner = Fake(answers=["wait", "ok"])
    context = Context(load_catalog=lambda: parts_catalog, registry=registry(),
                      outputs=artifact.parent, jobs=JobManager([runner]))

    def call(tool, **arguments):
        return server.call(context, TOOLS[tool], arguments)

    submitted = identify(artifact).digest
    named = {"path": artifact.name, "expected_digest": submitted, "target": "files"}
    early = call("start_verification_job", level="generated", **named).result.job_id
    (artifact / "model.urdf").write_text("<robot name='before the worker'/>")
    runner.gate.set()
    refused = context.jobs.wait(early, 10)
    assert refused.status == "rejected" and refused.report is None
    assert refused.diagnostics[0].code == "JOB_INPUT_REJECTED"

    named["expected_digest"] = identify(artifact).digest
    late = call("start_verification_job", level="generated", **named).result.job_id
    assert context.jobs.wait(late, 10).status == "done"
    verified = call("job_status", job_id=late)
    assert verified.diagnostics == [] and "changed since" not in verified.summary
    (artifact / "meshes" / "base.dae").write_bytes(b"after the worker")
    collected = call("job_status", job_id=late)
    assert collected.result.status == "done"
    assert collected.result.report.subject.artifact.digest == named["expected_digest"]
    assert [(d.code, d.severity) for d in collected.diagnostics] == [
        ("ARTIFACT_CHANGED", "warning")]
    assert collected.diagnostics[0].observed == identify(artifact).digest
    assert "changed since" in collected.summary
    report = collected.result.report.model_dump(mode="json", by_alias=True)
    now = Current(subjects=(identify(artifact).digest,))
    for evidence in read(report, "job.json"):
        freshness, why = _freshness(evidence, now)
        assert (freshness, [d.code for d in why]) == ("stale", ["REPORT_STALE_BYTES"])
