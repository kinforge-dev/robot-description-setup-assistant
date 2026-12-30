"""Workspace roots, staging, the runner and handles (#239). Uses only temporary folders."""
from __future__ import annotations

import errno
import hashlib
import os
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest
from rdsa.workspace import HandleRegistry, Limits, Workspace, WorkspaceError, publish_directory
from rdsa.workspace.archives import extract_zip
from rdsa.workspace.roots import STAGING
from rdsa.workspace.runner import ExecutionPolicy, Operation, Param, Runner
from rdsa.workspace.safe_xml import parse_xml
from rdsa.workspace.staging import inventory_digest, publish_file, rename_noreplace, sweep_stale


def snapshot(root: Path) -> dict[str, str]:
    """Every file and link under root with its content digest, staging left out."""
    found = {}
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if name != STAGING]
        for name in names:
            path = Path(folder, name)
            key = path.relative_to(root).as_posix()
            found[key] = (f"link:{os.readlink(path)}" if path.is_symlink()
                          else hashlib.sha256(path.read_bytes()).hexdigest())
    return found


@pytest.fixture
def roots(tmp_path: Path) -> Workspace:
    (tmp_path / "in" / "pkg").mkdir(parents=True)
    (tmp_path / "in" / "pkg" / "robot.urdf").write_text("<robot name='r'/>")
    (tmp_path / "out" / "keep").mkdir(parents=True)
    (tmp_path / "out" / "keep" / "sentinel.txt").write_text("user file")
    (tmp_path / "secret.txt").write_text("outside")
    return Workspace(tmp_path / "in", tmp_path / "out")


def staging_is_empty(workspace: Workspace) -> bool:
    staging = workspace.output_root / STAGING
    return not staging.exists() or not any(staging.iterdir())


# Roots and paths

def test_roots_must_not_overlap(tmp_path: Path) -> None:
    (tmp_path / "a" / "b").mkdir(parents=True)
    for source, target in (("a", "a"), ("a", "a/b"), ("a/b", "a")):
        with pytest.raises(WorkspaceError) as error:
            Workspace(tmp_path / source, tmp_path / target)
        assert error.value.code == "WORKSPACE_ROOTS_OVERLAP"
    with pytest.raises(WorkspaceError) as error:
        Workspace(tmp_path / "missing", tmp_path / "a")
    assert error.value.code == "WORKSPACE_ROOT_MISSING"


@pytest.mark.parametrize(("path", "code"), [
    ("../secret.txt", "WORKSPACE_OUTSIDE_ROOT"),
    ("pkg/../../secret.txt", "WORKSPACE_OUTSIDE_ROOT"),
    ("/etc/passwd", "WORKSPACE_PATH_ABSOLUTE"),
    ("C:/Windows", "WORKSPACE_PATH_ABSOLUTE"),
    ("pkg\\robot.urdf", "WORKSPACE_PATH_INVALID"),
    ("", "WORKSPACE_PATH_INVALID"),
    ("pkg/none.urdf", "WORKSPACE_PATH_MISSING"),
])
def test_input_paths_stay_inside(roots: Workspace, path: str, code: str) -> None:
    with pytest.raises(WorkspaceError) as error:
        roots.input_path(path)
    assert error.value.code == code
    assert error.value.diagnostics[0].next_action


def test_symlink_leaving_the_root_is_refused(roots: Workspace) -> None:
    (roots.input_root / "pkg" / "leak.urdf").symlink_to(roots.input_root.parent / "secret.txt")
    (roots.input_root / "pkg" / "inner.urdf").symlink_to("robot.urdf")
    (roots.input_root / "away").symlink_to(roots.input_root.parent, target_is_directory=True)
    with pytest.raises(WorkspaceError) as error:
        roots.input_path("pkg/leak.urdf")
    assert error.value.code == "WORKSPACE_LINK_ESCAPES"
    assert roots.input_path("pkg/inner.urdf").name == "robot.urdf"
    files, escaping = roots.files(".")
    assert sorted(roots.relative(file) for file in files) == ["pkg/inner.urdf", "pkg/robot.urdf"]
    assert sorted(escaping) == ["away", "pkg/leak.urdf"]


def test_too_many_files(tmp_path: Path) -> None:
    (tmp_path / "in").mkdir()
    (tmp_path / "out").mkdir()
    for index in range(4):
        (tmp_path / "in" / f"{index}.txt").write_text("x")
    workspace = Workspace(tmp_path / "in", tmp_path / "out", Limits(max_files=3))
    with pytest.raises(WorkspaceError) as error:
        workspace.files()
    assert error.value.code == "INPUT_TOO_LARGE"


def test_output_names(roots: Workspace) -> None:
    for name, code in (("keep", "OUTPUT_EXISTS"), ("keep/sentinel.txt", "OUTPUT_EXISTS"),
                       (STAGING, "OUTPUT_NAME_INVALID"), ("../x", "WORKSPACE_OUTSIDE_ROOT"),
                       (".", "OUTPUT_NAME_INVALID")):
        with pytest.raises(WorkspaceError) as error:
            roots.output_path(name)
        assert error.value.code == code, name
    (roots.output_root / "link").symlink_to(roots.input_root, target_is_directory=True)
    with pytest.raises(WorkspaceError) as error:
        roots.output_path("link/new")
    assert error.value.code == "WORKSPACE_LINK_ESCAPES"
    assert roots.output_path("new/deeper").parent.name == "new"


# Staging and publishing

def write_package(folder: Path) -> None:
    (folder / "urdf").mkdir(parents=True)
    (folder / "urdf" / "r.urdf").write_text("<robot name='r'/>")
    (folder / "package.xml").write_text("<package/>")


def test_publish_once_with_inventory(roots: Workspace) -> None:
    before = snapshot(roots.output_root)
    published = publish_directory(roots, "r_bringup", write_package,
                                  expected=["package.xml", "urdf/r.urdf"])
    assert published.path == roots.output_root / "r_bringup"
    assert [entry.path for entry in published.inventory] == ["package.xml", "urdf/r.urdf"]
    assert published.digest == inventory_digest(published.inventory)
    assert published.digest.startswith("sha256:")
    after = snapshot(roots.output_root)
    assert {key: value for key, value in after.items() if key in before} == before
    assert staging_is_empty(roots)
    with pytest.raises(WorkspaceError) as error:
        publish_directory(roots, "r_bringup", write_package)
    assert error.value.code == "OUTPUT_EXISTS"
    assert snapshot(roots.output_root) == after


def test_same_bytes_same_digest(roots: Workspace) -> None:
    first = publish_directory(roots, "a", write_package)
    second = publish_directory(roots, "b", write_package)
    assert first.digest == second.digest


def test_publish_file(roots: Workspace) -> None:
    published = publish_file(roots, "r.zip", b"PK")
    assert published.path.read_bytes() == b"PK"
    assert published.inventory[0].path == "r.zip"
    with pytest.raises(WorkspaceError) as error:
        publish_file(roots, "r.zip", b"other")
    assert error.value.code == "OUTPUT_EXISTS"
    assert published.path.read_bytes() == b"PK"


@pytest.mark.parametrize("failure", ["disk", "cancel", "bug", "inventory", "link", "nothing"])
def test_failures_publish_nothing(roots: Workspace, failure: str) -> None:
    before = snapshot(roots.output_root)

    def build(folder: Path) -> None:
        write_package(folder)
        if failure == "disk":
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        if failure == "cancel":
            raise KeyboardInterrupt
        if failure == "bug":
            raise RuntimeError("exporter bug")
        if failure == "link":
            (folder / "escape").symlink_to("/etc/passwd")
        if failure == "nothing":
            import shutil
            shutil.rmtree(folder)

    expected = ["package.xml"] if failure == "inventory" else None
    error_type = {"cancel": KeyboardInterrupt, "bug": RuntimeError}.get(failure, WorkspaceError)
    with pytest.raises(error_type) as error:
        publish_directory(roots, "r_bringup", build, expected=expected)
    if isinstance(error.value, WorkspaceError):
        assert error.value.code == {"disk": "STAGING_FAILED", "inventory": "INVENTORY_MISMATCH",
                                    "link": "INVENTORY_INVALID",
                                    "nothing": "STAGING_FAILED"}[failure]
    assert snapshot(roots.output_root) == before
    assert not (roots.output_root / "r_bringup").exists()
    assert staging_is_empty(roots)


def test_simultaneous_exports_one_wins(roots: Workspace) -> None:
    start = threading.Barrier(8)
    outcomes: list[str] = []

    def export(index: int) -> None:
        def build(folder: Path) -> None:
            folder.mkdir()
            (folder / "who.txt").write_text(str(index))
            start.wait()
        try:
            publish_directory(roots, "same", build)
            outcomes.append("published")
        except WorkspaceError as error:
            outcomes.append(error.code)

    threads = [threading.Thread(target=export, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("published") == 1
    assert set(outcomes) == {"published", "OUTPUT_EXISTS"}
    assert len(list((roots.output_root / "same").iterdir())) == 1
    assert staging_is_empty(roots)


def test_rename_noreplace_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from rdsa.workspace import staging

    monkeypatch.setattr(staging, "_RENAME", None)
    (tmp_path / "a").mkdir()
    (tmp_path / "taken").mkdir()
    (tmp_path / "f").write_text("f")
    with pytest.raises(FileExistsError):
        rename_noreplace(tmp_path / "a", tmp_path / "taken")
    rename_noreplace(tmp_path / "a", tmp_path / "b")
    rename_noreplace(tmp_path / "f", tmp_path / "g")
    with pytest.raises(FileExistsError):
        rename_noreplace(tmp_path / "g", tmp_path / "b")
    assert (tmp_path / "b").is_dir() and (tmp_path / "g").read_text() == "f"


def test_sweep_stale(roots: Workspace) -> None:
    staging = roots.output_root / STAGING
    (staging / "job-dead").mkdir(parents=True)
    (staging / "job-dead" / ".owner.json").write_text('{"pid": 999999999, "created": 0}')
    (staging / "job-live").mkdir()
    (staging / "job-live" / ".owner.json").write_text(f'{{"pid": {os.getpid()}, "created": 0}}')
    assert sweep_stale(roots) == ["job-dead"]
    assert (staging / "job-live").is_dir()


# Archives

def make_zip(path: Path, members: dict[str, bytes], link: str | None = None) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
        if link:
            info = zipfile.ZipInfo(link)
            info.external_attr = (0o120777 << 16)
            archive.writestr(info, "/etc/passwd")
    return path


@pytest.mark.parametrize(("members", "link", "code"), [
    ({"../evil": b"x"}, None, "ARCHIVE_UNSAFE_MEMBER"),
    ({"/abs": b"x"}, None, "ARCHIVE_UNSAFE_MEMBER"),
    ({"a/Readme": b"x", "a/README": b"y"}, None, "ARCHIVE_DUPLICATE_MEMBER"),
    ({"a": b"x", "a/b": b"y"}, None, "ARCHIVE_DUPLICATE_MEMBER"),
    ({"ok": b"x"}, "lnk", "ARCHIVE_LINK"),
    ({str(index): b"" for index in range(5)}, None, "ARCHIVE_TOO_MANY_MEMBERS"),
    ({"big": b"0" * 5000}, None, "ARCHIVE_TOO_LARGE"),
])
def test_unsafe_archives(tmp_path: Path, members: dict[str, bytes], link: str | None,
                         code: str) -> None:
    archive = make_zip(tmp_path / "a.zip", members, link)
    with pytest.raises(WorkspaceError) as error:
        extract_zip(archive, tmp_path / "x", Limits(max_files=4, max_file_bytes=4096))
    assert error.value.code == code
    assert not (tmp_path / "x").exists()
    assert not (tmp_path / "evil").exists()


def test_archive_extracts(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "a.zip", {"pkg/package.xml": b"<package/>", "pkg/u/r.urdf": b"r"})
    assert extract_zip(archive, tmp_path / "x") == ["pkg/package.xml", "pkg/u/r.urdf"]
    assert (tmp_path / "x" / "pkg" / "u" / "r.urdf").read_bytes() == b"r"
    (tmp_path / "bad.zip").write_bytes(b"not a zip")
    with pytest.raises(WorkspaceError) as error:
        extract_zip(tmp_path / "bad.zip", tmp_path / "y")
    assert error.value.code == "ARCHIVE_INVALID"


# XML

def test_xml_entities_and_bounds(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET")
    external = (f'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file://{secret}">]>'
                f"<robot>&x;</robot>").encode()
    laughs = (b'<!DOCTYPE r [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]><robot>&b;</robot>')
    for data in (external, laughs):
        with pytest.raises(WorkspaceError) as error:
            parse_xml(data, entity="r.urdf")
        assert error.value.code == "XML_DOCTYPE_FORBIDDEN"
    with pytest.raises(WorkspaceError) as error:
        parse_xml(b"<a>" * 50 + b"</a>" * 50, Limits(max_xml_depth=20))
    assert error.value.code == "XML_TOO_DEEP"
    with pytest.raises(WorkspaceError) as error:
        parse_xml(b"<robot>\n<link>\n</robot>", entity="r.urdf")
    assert error.value.code == "XML_MALFORMED"
    assert error.value.diagnostics[0].evidence.startswith("line 3")
    with pytest.raises(WorkspaceError) as error:
        parse_xml(b"<a/>" + b" " * 100, Limits(max_xml_bytes=10))
    assert error.value.code == "XML_TOO_LARGE"
    assert parse_xml(b"<robot name='r'><link name='a'/></robot>").find("link").get("name") == "a"


# Runner

PYTHON = sys.executable


def operations() -> dict[str, Operation]:
    return {
        "echo": Operation("echo", {"word": Param("identifier")},
                          lambda a: [PYTHON, "-c", "import sys; print(sys.argv[1])", a["word"]]),
        "fail": Operation("fail", {}, lambda a: [PYTHON, "-c", "raise SystemExit(3)"]),
        "noisy": Operation("noisy", {}, lambda a: [PYTHON, "-c", "print('x' * 100000)"]),
        # Starts a child that would write a marker after a second, then sleeps.
        "hang": Operation("hang", {"marker": Param("path")}, lambda a: [
            PYTHON, "-c",
            "import subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, '-c', "
            "f'import time; time.sleep(1); open({sys.argv[1]!r}, \"w\").write(\"late\")'])\n"
            "time.sleep(60)", a["marker"]], timeout_s=0.5),
        "fetch": Operation("fetch", {}, lambda a: [PYTHON, "-c", "pass"], needs_network=True),
        "missing": Operation("missing", {}, lambda a: ["/no/such/program"]),
    }


def job_folder(workspace: Workspace) -> Path:
    folder = workspace.output_root / STAGING / "job-test"
    folder.mkdir(parents=True)
    return folder


def test_read_only_runs_nothing(roots: Workspace) -> None:
    runner = Runner(roots, operations())
    with pytest.raises(WorkspaceError) as error:
        runner.run("echo", {"word": "hi"}, job_folder(roots))
    assert error.value.code == "OPERATION_NOT_ALLOWED"
    assert [(i.operation, i.allowed) for i in runner.invocations] == [("echo", False)]


@pytest.mark.parametrize(("operation", "arguments", "code"), [
    ("shell", {}, "OPERATION_UNKNOWN"),
    ("echo", {"word": "hi; touch /tmp/pwned"}, "ARGUMENT_INVALID"),
    ("echo", {"word": "$(id)"}, "ARGUMENT_INVALID"),
    ("echo", {}, "ARGUMENT_INVALID"),
    ("echo", {"word": "a", "extra": 1}, "ARGUMENT_INVALID"),
    ("hang", {"marker": "../../escape"}, "WORKSPACE_OUTSIDE_ROOT"),
    ("fetch", {}, "NETWORK_NOT_ALLOWED"),
])
def test_refused_operations(roots: Workspace, operation: str, arguments: dict, code: str) -> None:
    runner = Runner(roots, operations(), ExecutionPolicy(frozenset(operations()) | {"shell"}))
    before = snapshot(roots.output_root.parent)
    with pytest.raises(WorkspaceError) as error:
        runner.run(operation, arguments, job_folder(roots))
    assert error.value.code == code
    assert snapshot(roots.output_root.parent) == before
    assert not runner.invocations[-1].allowed


def test_runs_outside_staging_refused(roots: Workspace) -> None:
    runner = Runner(roots, operations(), ExecutionPolicy(frozenset({"echo"})))
    with pytest.raises(WorkspaceError) as error:
        runner.run("echo", {"word": "hi"}, roots.output_root / "keep")
    assert error.value.code == "WORKSPACE_OUTSIDE_ROOT"


def test_job_results(roots: Workspace) -> None:
    runner = Runner(roots, operations(), ExecutionPolicy(frozenset(operations())),
                    Limits(max_log_bytes=1000))
    folder = job_folder(roots)
    done = runner.run("echo", {"word": "hello"}, folder)
    assert (done.status, done.returncode, done.log.strip()) == ("pass", 0, "hello")
    failed = runner.run("fail", {}, folder)
    assert (failed.status, failed.diagnostics[0].code) == ("fail", "JOB_FAILED")
    noisy = runner.run("noisy", {}, folder)
    assert noisy.log_dropped_bytes > 90000 and len(noisy.log) < 1100
    missing = runner.run("missing", {}, folder)
    assert missing.diagnostics[0].code == "RUNTIME_UNAVAILABLE"
    assert runner.invocations[0].argv[-1] == "hello"


def test_timeout_kills_the_whole_group(roots: Workspace) -> None:
    runner = Runner(roots, operations(), ExecutionPolicy(frozenset({"hang"})))
    folder = job_folder(roots)
    result = runner.run("hang", {"marker": "marker.txt"}, folder)
    assert result.status == "fail" and result.diagnostics[0].code == "JOB_TIMEOUT"
    assert result.seconds < 5
    time.sleep(1.5)  # the child would have written its marker by now
    assert not (folder / "marker.txt").exists()


def test_cancel(roots: Workspace) -> None:
    operation = Operation("sleep", {}, lambda a: [PYTHON, "-c", "import time; time.sleep(60)"])
    runner = Runner(roots, {"sleep": operation}, ExecutionPolicy(frozenset({"sleep"})))
    cancel = threading.Event()
    threading.Timer(0.2, cancel.set).start()
    result = runner.run("sleep", {}, job_folder(roots), cancel)
    assert result.diagnostics[0].code == "JOB_CANCELLED" and result.seconds < 5


def test_log_hides_local_folders(roots: Workspace) -> None:
    operation = Operation("pwd", {}, lambda a: [PYTHON, "-c", "import os; print(os.getcwd())"])
    runner = Runner(roots, {"pwd": operation}, ExecutionPolicy(frozenset({"pwd"})))
    result = runner.run("pwd", {}, job_folder(roots))
    assert result.log.strip() == f"<output>/{STAGING}/job-test"


def test_parameter_kinds(roots: Workspace) -> None:
    folder = job_folder(roots)
    assert Param("integer", minimum=1, maximum=3).check("n", 2, folder) == 2
    for value in (True, 4, "2"):
        with pytest.raises(WorkspaceError):
            Param("integer", minimum=1, maximum=3).check("n", value, folder)
    assert Param("choice", ("jazzy", "humble")).check("ros", "jazzy", folder) == "jazzy"
    with pytest.raises(WorkspaceError):
        Param("choice", ("jazzy",)).check("ros", "rolling", folder)
    with pytest.raises(ValueError):
        Param("shell").check("x", "y", folder)


# Handles

def test_handles() -> None:
    now = [0.0]
    registry: HandleRegistry[dict] = HandleRegistry(ttl_s=10, maximum=2, clock=lambda: now[0])
    token = registry.issue("model", {"revision": "r1"}, session="s1", workspace="w1")
    assert token.startswith("model_")
    assert registry.resolve(token, "model", session="s1", workspace="w1") == {"revision": "r1"}
    cases = [((token, "model", "s2", "w1"), "HANDLE_FOREIGN"),
             ((token, "model", "s1", "w2"), "HANDLE_FOREIGN"),
             ((token, "artifact", "s1", "w1"), "HANDLE_UNKNOWN"),
             (("model_made_up", "model", "s1", "w1"), "HANDLE_UNKNOWN")]
    for (name, kind, session, workspace), code in cases:
        with pytest.raises(WorkspaceError) as error:
            registry.resolve(name, kind, session=session, workspace=workspace)
        assert error.value.code == code
    now[0] = 11
    with pytest.raises(WorkspaceError) as error:
        registry.resolve(token, "model", session="s1", workspace="w1")
    assert error.value.code == "HANDLE_EXPIRED"
    restarted: HandleRegistry[dict] = HandleRegistry()
    with pytest.raises(WorkspaceError) as error:
        restarted.resolve(token, "model", session="s1", workspace="w1")
    assert error.value.code == "HANDLE_UNKNOWN"
    second = registry.issue("model", {}, session="s1", workspace="w1")
    registry.issue("model", {}, session="s1", workspace="w1")  # pushes out the first
    with pytest.raises(WorkspaceError) as error:
        registry.resolve(token, "model", session="s1", workspace="w1")
    assert error.value.code == "HANDLE_UNKNOWN"
    registry.revoke(second)
    with pytest.raises(WorkspaceError):
        registry.resolve(second, "model", session="s1", workspace="w1")
    with pytest.raises(ValueError):
        registry.issue("Bad Kind", {}, session="s1", workspace="w1")


def test_workspace_id_differs(tmp_path: Path) -> None:
    for name in ("a", "b", "c"):
        (tmp_path / name).mkdir()
    first = Workspace(tmp_path / "a", tmp_path / "b")
    assert first.id != Workspace(tmp_path / "a", tmp_path / "c").id
