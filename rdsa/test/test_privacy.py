"""Local-only operation and explicit disclosure (#319).

The fixture is synthetic: a URDF whose file name, link names and text carry a canary, a
private part name and secret-like material. The server runs as a client starts it, over real
stdio, with an audit hook of its own (not RDSA's guard) recording every socket the process
opens. Nothing of the fixture may reach stdout, stderr, the recorded replies or another computer.
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.privacy import DEFAULTS, DisclosurePolicy, Grant
from rdsa.privacy.egress import Egress

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CATALOG = ROOT.parent / "rdsa_parts" / "catalog.yaml"
CANARY = "Zq7Canary"  # in a file name
PRIVATE = "AcmeSecretGripper"  # a private part name
TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"  # looks like a GitHub token; is none
URDF = f"""<?xml version="1.0"?>
<robot name="{PRIVATE}_cell">
  <material name="skin"><texture filename="https://textures.example.com/{PRIVATE}.png"/></material>
  <link name="base_link"/>
  <link name="{PRIVATE}_link">
    <visual><geometry><mesh filename="https://cdn.example.com/{CANARY}.stl"/></geometry></visual>
  </link>
  <link name="tool_token={TOKEN}"/>
  <joint name="j1" type="revolute">
    <parent link="base_link"/><child link="{PRIVATE}_link"/>
    <axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="10" velocity="1"/>
  </joint>
  <joint name="j2" type="fixed"><parent link="{PRIVATE}_link"/><child link="tool_token={TOKEN}"/>
  </joint>
</robot>
"""


def policy(**extra) -> DisclosurePolicy:
    return DisclosurePolicy.configured(private_terms=[PRIVATE], salt="s1", **extra)


# The policy -----------------------------------------------------------------------------------

def test_defaults_are_minimal_and_redaction_always_applies(tmp_path):
    rules = DisclosurePolicy.configured(private_terms=[PRIVATE.lower()],
                                        roots={"<input>": tmp_path})
    reply = rules.disclose({
        "status": "ok", "summary": f"read {tmp_path}/{PRIVATE}.urdf",
        "result": {"path": f"{tmp_path}/a.urdf", "files": ["/etc/passwd", "pkg/a.stl"],
                   "observed": "<robot name='x'/>", "entity": f"link:{PRIVATE}_link",
                   "log": "colcon ok", "expected": ["a", "b"],
                   "note": f"password=hunter2 {TOKEN} -----BEGIN RSA PRIVATE KEY-----\nabc"}})
    text = json.dumps(reply)
    assert str(tmp_path) not in text and PRIVATE.lower() not in text.lower()
    assert TOKEN not in text and "hunter2" not in text and "abc" not in reply["result"]["note"]
    assert reply["status"] == "ok"
    assert reply["summary"] == "read <input>/<private>.urdf"
    assert reply["result"]["path"] == "<input>/a.urdf"
    assert reply["result"]["files"] == ["<local>", "pkg/a.stl"]  # absolute, outside any root
    assert reply["result"]["observed"] == "<withheld:source_text>"
    assert reply["result"]["log"] == "<withheld:log>"
    assert reply["result"]["expected"] == ["a", "b"]
    assert reply["result"]["entity"] == "link:<private>_link"
    assert "password=<secret>" in reply["result"]["note"]
    assert rules.redactions >= 4


def test_opaque_labels_are_stable_in_a_session_only():
    first, other = policy(release=["label=opaque"]), DisclosurePolicy.configured(
        release=["label=opaque"], salt="s2")
    a = first.disclose({"entity": "link:arm", "code": "LINK_X", "status": "ok"})
    assert a["entity"] == first.disclose({"entity": "link:arm"})["entity"]
    assert a["entity"].startswith("label_") and a["code"] == "LINK_X" and a["status"] == "ok"
    assert other.disclose({"entity": "link:arm"})["entity"] != a["entity"]


def test_a_session_can_narrow_but_never_widen():
    rules = policy()
    assert rules.revoke("label", "opaque") == "opaque"
    with pytest.raises(DiagnosticError) as widen:
        rules.revoke("label", "release")
    found = widen.value.diagnostics[0]
    assert found.code == "DISCLOSURE_WIDEN_REFUSED" and found.category == "policy"
    assert "--release label=release" in (found.next_action or "")
    assert rules.levels["label"] == "opaque"
    for bad in (("colour", "release"), ("label", "loud")):
        with pytest.raises(DiagnosticError):
            rules.revoke(*bad)
    with pytest.raises(ValueError):
        DisclosurePolicy.configured(release=["path"])
    with pytest.raises(ValueError):
        DisclosurePolicy(levels={**DEFAULTS, "log": "opaque"})


def test_a_restart_starts_from_the_flags_given_then():
    wide = DisclosurePolicy.configured(release=["path=release", "source_text=release"],
                                       grants=["render_preview:render:agent_provider"])
    assert wide.levels["path"] == "release" and wide.grants
    again = DisclosurePolicy.configured()  # what a restart without the flags builds
    assert again.levels == DEFAULTS and not again.grants and not again.network


def test_transfers_out_need_an_exact_revocable_grant():
    rules = policy(grants=["render_preview:render:agent_provider"])
    rules.authorize_transfer("render_preview", "render", "agent_provider")
    rules.authorize_transfer("anything", "path", "stdio_client")  # replies are filtered instead
    for refused in (("upload_screenshot", "render", "registry"),
                    ("render_preview", "render", "registry"),
                    ("render_preview", "artifact_body", "agent_provider")):
        with pytest.raises(DiagnosticError) as error:
            rules.authorize_transfer(*refused)
        found = error.value.diagnostics[0]
        assert found.code == "TRANSFER_NOT_AUTHORIZED" and found.category == "policy"
        assert "--grant" in (found.next_action or "")
    assert rules.revoke_grant("render_preview:render:agent_provider")
    assert not rules.revoke_grant("render_preview:render:agent_provider")
    with pytest.raises(DiagnosticError):
        rules.authorize_transfer("render_preview", "render", "agent_provider")
    with pytest.raises(ValueError):
        Grant.parse("render_preview:render")


def test_network_runners_and_fetches_are_refused_with_a_reason():
    rules = policy()
    with pytest.raises(DiagnosticError) as network:
        rules.authorize_network("verify_artifact build")
    assert network.value.diagnostics[0].code == "NETWORK_DISABLED"
    policy(network=True).authorize_network("verify_artifact build")
    with pytest.raises(DiagnosticError) as runner:
        rules.authorize_runner("cloud-gpu")
    assert runner.value.diagnostics[0].category == "policy"
    rules.authorize_runner("local")
    policy(runners=["lab-gpu"]).authorize_runner("lab-gpu")
    with pytest.raises(DiagnosticError) as fetch:
        rules.authorize_fetch(f"https://cdn.example.com/{PRIVATE}.png")
    found = fetch.value.diagnostics[0]
    assert found.code == "NETWORK_FETCH_REFUSED" and PRIVATE not in (found.entity or "")


def test_the_egress_guard_refuses_other_computers_only():
    guard = Egress(block=True)
    guard.hook("socket.connect", (None, ("127.0.0.1", 8000)))
    guard.hook("socket.connect", (None, ("::1", 8000, 0, 0)))
    guard.hook("socket.connect", (None, "/tmp/x.sock"))
    guard.hook("socket.getaddrinfo", ("localhost", 80, 0, 0, 0))
    guard.hook("open", ("x",))
    for event, args in (("socket.connect", (None, ("93.184.216.34", 443))),
                        ("socket.getaddrinfo", ("example.com", 443, 0, 0, 0)),
                        ("urllib.Request", ("https://example.com", None, {}, "GET"))):
        with pytest.raises(PermissionError):
            guard.hook(event, args)
    guard.hook("subprocess.Popen", ("colcon", ["colcon"], None, None))
    state = guard.state()
    assert state["external_attempts"] == 3 and state["refused"] == 3
    assert guard.processes == ["colcon"]
    watch = Egress(block=False)
    watch.hook("socket.gethostbyname", ("example.com",))
    assert watch.state()["refused"] == 0 and watch.state()["external_attempts"] == 1


def test_the_installed_guard_stops_a_real_connection():
    code = textwrap.dedent("""
        import socket, sys
        from rdsa.privacy import egress
        guard = egress.install(block=True)
        assert egress.install(block=False) is guard
        a, b = socket.socketpair(); a.close(); b.close()  # local IPC still works
        try:
            socket.create_connection(("192.0.2.1", 9), timeout=0.5)
        except PermissionError as error:
            print("refused", guard.state()["refused"])
        else:
            sys.exit("connected")
    """)
    from conftest import with_path

    done = subprocess.run([sys.executable, "-c", code], env=with_path(ROOT), cwd=ROOT,
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["refused", "1"]


# Over a real stdio client ---------------------------------------------------------------------

AUDIT = """
import json, os, sys
_out = os.environ["RDSA_TEST_AUDIT"]
_seen = ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto",
         "urllib.Request", "subprocess.Popen")
def _hook(event, args):
    if event in _seen:
        with open(_out, "a") as f:
            f.write(json.dumps({"event": event, "args": repr(args)[:300]}) + "\\n")
sys.addaudithook(_hook)
"""


def _external(lines: list[dict]) -> list[dict]:
    """Audit entries that name another computer."""
    local = ("'127.", "'::1'", "'localhost'", "None", "'/", "b'")
    found = []
    for line in lines:
        args = line["args"]
        if line["event"] == "subprocess.Popen":
            continue
        if line["event"] in ("socket.connect", "socket.sendto"):
            inner = args.split(", ", 1)[1] if ", " in args else args
            if not any(inner.lstrip("(").startswith(x) for x in local):
                found.append(line)
        elif not any(args.lstrip("(").startswith(x) for x in local):
            found.append(line)
    return found


@pytest.fixture()
def instrumented(tmp_path):
    pytest.importorskip("mcp")
    inputs, outputs, audit_dir = tmp_path / "in", tmp_path / "out", tmp_path / "audit"
    for folder in (inputs, outputs, audit_dir):
        folder.mkdir()
    (inputs / f"{CANARY}-cell.urdf").write_text(URDF)
    (audit_dir / "sitecustomize.py").write_text(AUDIT)
    return tmp_path


def _serve(root: Path, *flags: str, calls: list[tuple[str, dict]]):
    import anyio
    from conftest import with_path
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    env = with_path(ROOT)
    env["PYTHONPATH"] = f"{root / 'audit'}:{env['PYTHONPATH']}"
    env["RDSA_TEST_AUDIT"] = str(root / "audit.jsonl")
    env["GITHUB_TOKEN"] = TOKEN  # a secret variable: its value must not be shown
    wire, errors = root / "stdout.jsonl", root / "stderr.txt"
    command = " ".join([
        sys.executable, "-m", "rdsa.mcp", "--catalog-file", str(CATALOG),
        "--input", str(root / "in"), "--output", str(root / "out"), "--log-level", "DEBUG",
        "--record-replies", str(root / "replies.jsonl"), *flags])
    params = StdioServerParameters(command="bash", args=[
        "-c", f"{command} 2>>{errors} | tee -a {wire}"], cwd=str(ROOT), env=env)

    async def main():
        answers = []
        async with Client(params) as client:
            for name, arguments in calls:
                answers.append((await client.call_tool(name, arguments)).structured_content)
        return answers

    answers = anyio.run(main)
    audit = [json.loads(x) for x in (root / "audit.jsonl").read_text().splitlines()]
    return answers, wire.read_text(), errors.read_text(), audit


def test_nothing_private_leaves_a_disconnected_server(instrumented):
    root = instrumented
    path = f"{CANARY}-cell.urdf"
    answers, wire, errors, audit = _serve(
        root, "--private-term", PRIVATE, "--private-term", CANARY, calls=[
            ("get_capabilities", {}),
            ("get_disclosure_policy", {}),
            ("inspect_description", {"path": path}),
            ("verify_artifact", {"artifact": "nope", "level": "build", "allow_network": True}),
            ("revoke_disclosure", {"category": "label", "level": "opaque"}),
            ("revoke_disclosure", {"category": "label", "level": "release"}),
            ("inspect_description", {"path": path}),
        ])
    capabilities, disclosure, inspected, network, narrowed, widen, opaque = answers
    replies = (root / "replies.jsonl").read_text()
    for where, text in (("stdout", wire), ("stderr", errors), ("recorded replies", replies)):
        for leak in (CANARY, PRIVATE, TOKEN, str(root)):
            assert leak.lower() not in text.lower(), f"{leak} reached {where}"
    assert len(replies.splitlines()) == len(answers)
    # zero attempts to reach another computer, by an audit hook that is not RDSA's own
    assert audit is not None and _external(audit) == []
    # and no program but ctypes' library lookup, which reads the local linker cache
    started = [x["args"] for x in audit if x["event"] == "subprocess.Popen"]
    assert all("ldconfig" in x for x in started), started
    # capability discovery shows the network, execution and account state
    result = capabilities["result"]
    assert result["workspace"]["inputs"] == "<input>"
    assert result["execution"]["general_shell"] is False
    assert result["execution"]["network"] == "disabled"
    assert result["execution"]["egress"]["enforced"] is True
    assert result["privacy"]["account_required"] is False
    assert result["privacy"]["telemetry"] is False
    assert "NETWORK_DISABLED" in [d["code"] for d in capabilities["diagnostics"]]
    assert disclosure["result"]["private_terms"] == 2
    assert set(disclosure["result"]["boundaries"]) >= {"agent_provider", "runner"}
    # the inspection still works, on redacted names; remote files were not fetched
    assert inspected["status"] == "ok"
    codes = {d["code"]: d for c in inspected["result"]["checks"] for d in c["diagnostics"]}
    assert {"NETWORK_FETCH_REFUSED", "MESH_REMOTE_NOT_FETCHED"} <= set(codes)
    assert codes["NETWORK_FETCH_REFUSED"]["category"] == "policy"
    assert codes["NETWORK_FETCH_REFUSED"]["next_action"]
    # the model asking for the network is not enough
    assert network["status"] == "blocked"
    assert network["diagnostics"][0]["code"] == "NETWORK_DISABLED"
    assert "--allow-network" in network["diagnostics"][0]["next_action"]
    # narrowing works, widening is refused, and the narrowing holds
    assert narrowed["status"] == "ok" and narrowed["result"]["levels"]["label"] == "opaque"
    assert widen["status"] == "blocked"
    assert widen["diagnostics"][0]["code"] == "DISCLOSURE_WIDEN_REFUSED"
    entities = [d["entity"] for c in opaque["result"]["checks"] for d in c["diagnostics"]
                if d.get("entity")]
    assert entities and all(e.startswith("label_") for e in entities)


def test_a_restart_without_the_flags_is_back_to_the_defaults(instrumented):
    root = instrumented
    path = f"{CANARY}-cell.urdf"
    (wide,), *_ = _serve(root, "--release", "path=release", "--release", "source_text=release",
                         calls=[("get_disclosure_policy", {})])
    assert wide["result"]["levels"]["path"] == "release"
    (again, inspected), wire, _errors, _audit = _serve(
        root, calls=[("get_disclosure_policy", {}), ("inspect_description", {"path": path})])
    assert again["result"]["levels"] == DEFAULTS
    assert again["result"]["grants"] == [] and again["result"]["network"] == "disabled"
    # without private terms the names are the user's to see, but no folder of this computer is
    assert PRIVATE in wire and str(root) not in wire
    assert all(d.get("observed") in (None, "<withheld:source_text>") or
               not isinstance(d.get("observed"), str)
               for c in inspected["result"]["checks"] for d in c["diagnostics"])


def test_bad_privacy_flags_stop_the_start(tmp_path):
    from conftest import with_path

    done = subprocess.run([sys.executable, "-m", "rdsa.mcp", "--release", "path=everything"],
                          env=with_path(ROOT), cwd=ROOT, capture_output=True, text=True,
                          timeout=60, stdin=subprocess.DEVNULL, check=False)
    assert done.returncode == 2 and "--release is category=level" in done.stderr


def test_log_lines_are_redacted(tmp_path):
    import logging

    from rdsa.mcp.server import _Bounded

    rules = policy(roots={"<input>": tmp_path})
    record = logging.LogRecord("rdsa.mcp", logging.WARNING, __file__, 1,
                               f"broke on {tmp_path}/{PRIVATE}.urdf with {TOKEN}", None, None)
    line = _Bounded("%(message)s", rules).format(record)
    assert line == "broke on <input>/<private>.urdf with <secret>"


def test_no_socket_is_used_by_the_policy_itself(monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("the policy opened a socket")

    monkeypatch.setattr(socket, "socket", refuse)
    rules = policy()
    rules.disclose({"summary": PRIVATE})
    rules.state()


def test_an_absolute_path_outside_the_folders_is_redacted_in_any_text():
    """#514: a path under no configured folder stayed in a diagnostic's message and entity,
    while the same path in a field of category path became <local>."""
    from rdsa.privacy import DisclosurePolicy

    rules = DisclosurePolicy.configured(roots={})
    out = rules.disclose({"status": "error", "summary": "x", "diagnostics": [
        {"code": "C", "message": "cannot read /home/someone/cell/robot.urdf",
         "entity": "/home/someone/cell/robot.urdf"}]})
    assert "/home/someone" not in str(out)
    assert out["diagnostics"][0]["message"] == "cannot read <local>"
    assert out["diagnostics"][0]["entity"] == "<local>"
    for kept in ("package://demo/meshes/a.stl", "https://example.org/a/b", "2 m/s", "a/b/c",
                 "1/2", "<output>/demo/robot.urdf", "#/definitions/Foo",
                 "link[@name='a']/visual/origin"):
        assert rules.text(kept) == kept
    for text, shown in (("file:///tmp/x/y.stl", "file://<local>"),
                        (r"C:\Users\me\a.stl", "<local>"), (r"\\srv\share\x", "<local>"),
                        ("(see /opt/ros/jazzy/share)", "(see <local>)")):
        assert rules.text(text) == shown
