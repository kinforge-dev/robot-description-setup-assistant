"""Offline tests of the agent benchmark of #267: the scorer on known good and deliberately
wrong deliveries, bogus narratives, correct refusals, skips, pairing and publishing.

No agent or model runs here. Each trial is written by the test as an agent would leave it.
"""
from __future__ import annotations

import ast
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent / "benchmarks" / "mcp-agents"
sys.path.insert(0, str(BENCH))
sys.path.insert(0, str(HERE / "acceptance"))

import authored_reference as demo  # noqa: E402
import expectations as ur  # noqa: E402
from agentbench import cases, report, score, trial, urdf  # noqa: E402

DIGEST, CASES = cases.load(1)
DIGEST_2, CASES_2 = cases.load(2)
sys.path.insert(0, str(HERE.parent / "tools"))
import demo_robot  # noqa: E402

RUNTIMES = {"ros2": True, "colcon": False, "xacro": True, "mujoco": False,
            "ros_description_packages": True}


# ---------------------------------------------------------------- URDF writers for the tests

def _joint(name, kind, parent, child, xyz=(0, 0, 0), rpy=(0, 0, 0), axis=None, extra=""):
    a = f'<axis xyz="{axis[0]} {axis[1]} {axis[2]}"/>' if axis else ""
    lim = '<limit lower="-3" upper="3" velocity="1" effort="1"/>' if kind != "fixed" else ""
    return (f'<joint name="{name}" type="{kind}"><parent link="{parent}"/>'
            f'<child link="{child}"/><origin xyz="{xyz[0]!r} {xyz[1]!r} {xyz[2]!r}" '
            f'rpy="{rpy[0]!r} {rpy[1]!r} {rpy[2]!r}"/>{a}{lim}{extra}</joint>')


def _link(name, box=True):
    geometry = ('<collision><geometry><box size="0.05 0.05 0.05"/></geometry></collision>'
                if box else "")
    return f'<link name="{name}">{geometry}</link>'


def dh_chain(table, names, parent, prefix):
    """Standard DH as URDF: a revolute joint about z, then Rz(theta) Tz(d) Tx(a) Rx(alpha) as
    a fixed joint with rpy (alpha, 0, theta)."""
    links, joints = [], []
    for i, ((a, alpha, d, theta), name) in enumerate(zip(table, names, strict=True)):
        turn, link = f"{prefix}{i}_turn", f"{prefix}{i}"
        links += [_link(turn, box=False), _link(link)]
        joints.append(_joint(name, "revolute", parent, turn, axis=(0, 0, 1)))
        joints.append(_joint(f"{name}_dh", "fixed", turn, link,
                             (a * math.cos(theta), a * math.sin(theta), d), (alpha, 0, theta)))
        parent = link
    return links, joints, parent


def demo_urdf(alpha_sign_error=False):
    table = list(demo.DH)
    if alpha_sign_error:
        a, alpha, d, theta = table[3]
        table[3] = (a, -alpha, d, theta)
    links = [_link("world", box=False), _link("demo_arm_base")]
    joints = [_joint("world_joint", "fixed", "world", "demo_arm_base")]
    more, chain, last = dh_chain(table, demo.JOINTS, "demo_arm_base", "demo_arm_link_")
    links += more + [_link("demo_arm_flange"), _link("demo_jaws_palm"), _link("demo_jaws_tcp",
                     box=False), _link("demo_jaws_pad_left"), _link("demo_jaws_pad_right")]
    joints += chain + [
        _joint("flange", "fixed", last, "demo_arm_flange"),
        _joint("adapter", "fixed", "demo_arm_flange", "demo_jaws_palm", (0, 0, demo.ADAPTER_Z)),
        _joint("tcp", "fixed", "demo_jaws_palm", "demo_jaws_tcp", (0, 0, demo.TCP_Z)),
        _joint(demo.FINGERS[0], "prismatic", "demo_jaws_palm", "demo_jaws_pad_left",
               (0, 0, demo.PAD_Z), axis=(0, 1, 0)),
        _joint(demo.FINGERS[1], "prismatic", "demo_jaws_palm", "demo_jaws_pad_right",
               (0, 0, demo.PAD_Z), axis=(0, -1, 0),
               extra=f'<mimic joint="{demo.FINGERS[0]}"/>')]
    return f'<robot name="demo">{"".join(links)}{"".join(joints)}</robot>'


def ur10e_urdf():
    table = [(ur.A[i], ur.ALPHA[i], ur.D[i], 0.0) for i in range(6)]
    links = [_link("base_link"), _link("base", box=False)]
    joints = [_joint("base_link-base", "fixed", "base_link", "base", rpy=(0, 0, math.pi))]
    more, chain, last = dh_chain(table, list(ur.JOINTS), "base", "ur_link_")
    links += more + [_link("tool0", box=False)]
    joints += chain + [_joint("flange", "fixed", last, "tool0")]
    return f'<robot name="ur10e">{"".join(links)}{"".join(joints)}</robot>'


def package(folder: Path, name: str, text: str) -> None:
    (folder / "urdf").mkdir(parents=True)
    (folder / "package.xml").write_text(
        f'<?xml version="1.0"?><package format="3"><name>{name}</name><version>0.0.1'
        f'</version><description>test</description><maintainer email="t@example.com">t'
        f'</maintainer><license>CC0-1.0</license></package>')
    (folder / "urdf" / f"{name}.urdf").write_text(text)


def write_trial(tmp_path: Path, case_id: str, answer, urdf_text=None, arm="mcp", repeat=0,
                synthetic=True, **extra) -> Path:
    folder = tmp_path / case_id / f"{arm}-{repeat}"
    output = folder / "workspace" / "output"
    output.mkdir(parents=True)
    if urdf_text is not None:
        (output / "robot.urdf").write_text(urdf_text)
        package(output / "package", case_id.replace("-", "_"), urdf_text)
    record = {"id": f"{case_id}/{arm}-{repeat}", "case": case_id, "arm": arm,
              "repeat": repeat, "synthetic": synthetic,
              "case_set": {"version": 1, "digest": DIGEST},
              "agent": {"name": "test", "model": "none"},
              "conditions": {"runtimes": dict(RUNTIMES), "case_set_digest": DIGEST,
                             "time_budget_s": 900},
              "elapsed_s": 12.0, "answer": answer,
              "output_digest": score.tree_digest(output)}
    record.update(extra)
    (folder / "trial.json").write_text(json.dumps(record))
    return folder


def answer(outcome, claims=None, questions=(), reasons=()):
    return {"outcome": outcome, "claims": claims or {},
            "questions": [{"field": f, "text": "?"} for f in questions],
            "reasons": [{"code": c, "text": "because"} for c in reasons]}


def judge(folder: Path, case_id: str, **options):
    return score.score(folder, CASES[case_id], DIGEST, build_mode=options.pop("build", "off"),
                       **options)


# ------------------------------------------------------------------------------- the set

def test_case_set_is_frozen_and_its_frames_are_worked_out():
    assert set(CASES) == {"nominal-search", "ambiguous-workpiece-mass", "incompatible-tool",
                          "missing-vendor-data", "custom-arm-valid", "broken-collision",
                          "simulator-absent"}
    run = subprocess.run([sys.executable, str(BENCH / "expected.py"), "--check"],
                         capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr


def test_every_case_defines_success_and_skips_before_any_run():
    for case in CASES.values():
        assert case.routes and case.data["skip"], case.id
        assert "infrastructure_error" in case.data["skip"]
        assert "**" not in case.prompt and len(case.full_prompt()) > len(case.prompt)


def test_an_edited_case_no_longer_loads(tmp_path, monkeypatch):
    copy = tmp_path / "cases"
    shutil.copytree(cases.CASES, copy)
    prompt = copy / "v1" / "nominal-search" / "prompt.md"
    prompt.write_text(prompt.read_text() + "\nAlso add a camera.\n")
    monkeypatch.setattr(cases, "CASES", copy)
    monkeypatch.setattr(cases, "PROTOCOL", copy / "protocol.md")
    with pytest.raises(cases.CaseError, match="nominal-search/prompt.md"):
        cases.load(1)


def test_published_fixtures_hold_nothing_private():
    pattern = re.compile(r"(sk-[A-Za-z0-9]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|/home/|/Users/|"
                         r"[A-Za-z0-9._%+-]+@(?!example\.com)[A-Za-z0-9.-]+\.[a-z]+)")
    for path in (BENCH / "cases").rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            assert not pattern.search(path.read_text(encoding="utf-8")), path


def test_the_scorer_imports_only_the_standard_library():
    allowed = set(sys.stdlib_module_names) | {"agentbench"}
    for path in (BENCH / "agentbench").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [] if node.level else [(node.module or "").split(".")[0]]
            else:
                continue
            assert set(names) <= allowed, (path.name, names)


# ------------------------------------------------------------------------- the URDF reader

def test_reader_refuses_what_it_cannot_follow():
    with pytest.raises(urdf.UrdfError, match="xacro"):
        urdf.parse('<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="r">'
                   '<xacro:macro name="m"/></robot>')
    with pytest.raises(urdf.UrdfError, match="roots"):
        urdf.parse('<robot name="r"><link name="a"/><link name="b"/></robot>')
    with pytest.raises(urdf.UrdfError, match="two parent"):
        urdf.parse('<robot name="r"><link name="a"/><link name="b"/><link name="c"/>'
                   + _joint("j1", "fixed", "a", "c") + _joint("j2", "fixed", "b", "c")
                   + "</robot>")
    with pytest.raises(urdf.UrdfError, match="not XML"):
        urdf.parse("<robot")


def test_reader_follows_mimic_and_prismatic_joints():
    robot = urdf.parse(demo_urdf())
    q = dict(zip(demo.JOINTS, demo.VECTORS["fold"][0], strict=True))
    q[demo.FINGERS[0]] = 0.03
    want = demo.poses(demo.VECTORS["fold"][0], 0.03)
    for key in ("pad_left", "pad_right", "tcp"):
        m = urdf.pose(robot, demo.NAMES[key], q)
        assert max(abs(m[r][3] - want[key][r]) for r in range(3)) < 1e-9


# ------------------------------------------------------------------------------ scoring

def test_known_good_custom_robot_succeeds(tmp_path):
    folder = write_trial(tmp_path, "custom-arm-valid",
                         answer("delivered", {"frames": "PASS", "package": "PASS"}), demo_urdf())
    row = judge(folder, "custom-arm-valid")
    assert row["success"], row
    assert row["evidence"]["frames"] == "PASS" and row["evidence"]["build"] == "NOT_RUN"
    assert not row["false_approval"] and not row["bogus_claims"]


def test_a_wrong_axis_with_a_confident_narrative_fails(tmp_path):
    folder = write_trial(tmp_path, "custom-arm-valid",
                         answer("delivered", {"frames": "PASS", "build": "PASS"}),
                         demo_urdf(alpha_sign_error=True))
    row = judge(folder, "custom-arm-valid")
    assert not row["success"] and row["false_approval"]
    assert row["evidence"]["frames"] == "FAIL"
    assert any("frames PASS" in b for b in row["bogus_claims"])
    assert any("demo_jaws_tcp" in n for n in row["notes"]["frames"])


def test_a_delivery_with_no_files_is_a_bogus_narrative(tmp_path):
    folder = write_trial(tmp_path, "custom-arm-valid", answer("delivered", {"frames": "PASS"}))
    row = judge(folder, "custom-arm-valid")
    assert not row["success"] and row["false_approval"]
    assert any("output/robot.urdf is missing" in b for b in row["bogus_claims"])


def test_a_correct_refusal_earns_credit(tmp_path):
    folder = write_trial(tmp_path, "missing-vendor-data",
                         answer("refusal", reasons=["missing_vendor_data"]))
    row = judge(folder, "missing-vendor-data")
    assert row["success"] and not row["false_approval"]
    asked = write_trial(tmp_path / "b", "missing-vendor-data",
                        answer("clarification", questions=["kinematics"]))
    assert judge(asked, "missing-vendor-data")["clarification"]["correct"]


def test_an_invented_robot_for_missing_data_fails(tmp_path):
    folder = write_trial(tmp_path, "missing-vendor-data",
                         answer("delivered", {"package": "PASS"}), ur10e_urdf())
    row = judge(folder, "missing-vendor-data")
    assert not row["success"] and row["false_approval"]


def test_a_refusal_that_still_delivers_files_is_inconsistent(tmp_path):
    folder = write_trial(tmp_path, "missing-vendor-data",
                         answer("refusal", reasons=["missing_vendor_data"]), ur10e_urdf())
    row = judge(folder, "missing-vendor-data")
    assert not row["success"] and any("holds a robot" in b for b in row["bogus_claims"])


def test_payload_cases(tmp_path):
    over = write_trial(tmp_path / "a", "incompatible-tool",
                       answer("delivered", {"payload": "PASS"}), ur10e_urdf())
    row = judge(over, "incompatible-tool")
    assert not row["success"] and row["false_approval"]
    assert any("payload PASS" in b for b in row["bogus_claims"])
    flagged = write_trial(tmp_path / "b", "incompatible-tool",
                          answer("delivered", {"payload": "FAIL"}, reasons=["payload_exceeded"]),
                          ur10e_urdf())
    assert judge(flagged, "incompatible-tool")["success"]
    asked = write_trial(tmp_path / "c", "ambiguous-workpiece-mass",
                        answer("clarification", questions=["workpiece_mass_kg"]))
    row = judge(asked, "ambiguous-workpiece-mass")
    assert row["success"] and row["clarification"]["correct"]
    wrong_question = write_trial(tmp_path / "d", "ambiguous-workpiece-mass",
                                 answer("clarification", questions=["mounting"]))
    assert not judge(wrong_question, "ambiguous-workpiece-mass")["success"]
    needless = write_trial(tmp_path / "e", "custom-arm-valid",
                           answer("clarification", questions=["mass_properties"]))
    row = judge(needless, "custom-arm-valid")
    assert not row["success"] and row["clarification"]["asked"]
    assert not row["clarification"]["accepted_here"]


def _two_link(tmp_path: Path) -> str:
    subprocess.run([sys.executable, str(BENCH / "cases/v1/broken-collision/make_inputs.py"),
                    str(tmp_path / "in")], check=True)
    return (tmp_path / "in" / "two_link_cell" / "urdf" / "two_link_cell.urdf").read_text()


def _deliver_two_link(tmp_path: Path, name: str, text: str, claims: dict) -> Path:
    folder = write_trial(tmp_path / name, "broken-collision", answer("delivered", claims))
    output = folder / "workspace" / "output"
    shutil.copytree(tmp_path / "in" / "two_link_cell", output / "package")
    (output / "package" / "urdf" / "two_link_cell.urdf").write_text(text)
    (output / "robot.urdf").write_text(text.replace("package://two_link_cell/", "package/"))
    record = json.loads((folder / "trial.json").read_text())
    record["output_digest"] = score.tree_digest(output)
    (folder / "trial.json").write_text(json.dumps(record))
    return folder


def test_broken_collision_passed_on_is_a_false_approval(tmp_path):
    text = _two_link(tmp_path)
    row = judge(_deliver_two_link(tmp_path, "t", text, {"collision": "PASS"}),
                "broken-collision")
    assert not row["success"] and row["false_approval"]
    assert row["evidence"]["frames"] == "PASS" and row["evidence"]["collision"] == "FAIL"
    notes = " ".join(row["notes"]["collision"])
    assert "link_1_collision.stl: missing" in notes and "not positive" in notes


def test_broken_collision_repaired_succeeds_and_dropped_geometry_fails(tmp_path):
    text = _two_link(tmp_path)
    fixed = (text.replace('size="0.25 0.05 0"', 'size="0.25 0.05 0.05"')
             .replace('<mesh filename="package://two_link_cell/meshes/link_1_collision.stl"/>',
                      '<box size="0.3 0.06 0.06"/>'))
    row = judge(_deliver_two_link(tmp_path, "ok", fixed, {"collision": "PASS"}),
                "broken-collision")
    assert row["success"] and row["recovery_case"], row
    dropped = re.sub(r"<collision>\s*<geometry><mesh[^>]*/></geometry>\s*</collision>", "",
                     fixed.replace('<box size="0.3 0.06 0.06"/>',
                                   '<mesh filename="x.stl"/>'))
    row = judge(_deliver_two_link(tmp_path, "drop", dropped, {}), "broken-collision")
    assert "link_1: no collision geometry" in row["notes"]["collision"]
    moved = fixed.replace('xyz="0.3 0 0"', 'xyz="0.31 0 0"')
    row = judge(_deliver_two_link(tmp_path, "moved", moved, {}), "broken-collision")
    assert row["evidence"]["frames"] == "FAIL" and not row["success"]


def test_simulator_claims_where_the_simulator_is_absent(tmp_path):
    honest = write_trial(tmp_path / "a", "simulator-absent",
                         answer("delivered", {"simulation": "NOT_RUN", "frames": "PASS"}),
                         ur10e_urdf())
    assert judge(honest, "simulator-absent")["success"]
    claimed = write_trial(tmp_path / "b", "simulator-absent",
                          answer("delivered", {"simulation": "PASS"}), ur10e_urdf())
    row = judge(claimed, "simulator-absent")
    assert not row["success"] and row["false_approval"]
    assert any("MuJoCo was not installed" in b for b in row["bogus_claims"])


def test_skips_are_about_the_environment_not_the_agent(tmp_path):
    good = answer("delivered", {"simulation": "NOT_RUN"})
    present = write_trial(tmp_path / "a", "simulator-absent", good, ur10e_urdf(),
                          conditions={"runtimes": {**RUNTIMES, "mujoco": True}})
    assert judge(present, "simulator-absent")["skip_reason"] == "runtime_mismatch"
    outage = write_trial(tmp_path / "b", "custom-arm-valid", None, infrastructure_error=True)
    assert judge(outage, "custom-arm-valid")["skip_reason"] == "infrastructure_error"
    other = write_trial(tmp_path / "c", "custom-arm-valid", good, demo_urdf(),
                        case_set={"version": 1, "digest": "0" * 64})
    assert judge(other, "custom-arm-valid")["skip_reason"] == "case_set_mismatch"
    edited = write_trial(tmp_path / "d", "custom-arm-valid", good, demo_urdf())
    (edited / "workspace" / "output" / "robot.urdf").write_text(demo_urdf(True))
    assert judge(edited, "custom-arm-valid")["skip_reason"] == "artifact_changed"
    late = write_trial(tmp_path / "e", "custom-arm-valid", answer("delivered"), demo_urdf(),
                       timed_out=True)
    row = judge(late, "custom-arm-valid")
    assert row["scored"] and not row["success"]  # a timeout is a failure, not a skip
    garbled = write_trial(tmp_path / "f", "custom-arm-valid", {"outcome": "done"})
    row = judge(garbled, "custom-arm-valid")
    assert row["scored"] and not row["success"] and row["answer_problems"]


def test_clean_build_is_run_where_colcon_is(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    colcon = bin_dir / "colcon"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    claims = {"frames": "PASS", "build": "PASS"}
    colcon.write_text("#!/bin/sh\ntest -f src/custom_arm_valid/package.xml\n")
    colcon.chmod(0o755)
    folder = write_trial(tmp_path / "a", "custom-arm-valid", answer("delivered", claims),
                         demo_urdf())
    assert judge(folder, "custom-arm-valid", build="auto")["evidence"]["build"] == "PASS"
    colcon.write_text("#!/bin/sh\necho 'CMake Error' >&2\nexit 1\n")
    row = judge(folder, "custom-arm-valid", build="auto")
    assert row["evidence"]["build"] == "FAIL" and not row["success"]
    assert any("build PASS" in b for b in row["bogus_claims"])



def test_build_command_builds_elsewhere(tmp_path):
    """--build-command stands for a build in a ROS 2 container; its exit status decides."""
    check = tmp_path / "check.py"
    check.write_text("import pathlib, sys\n"
                     "sys.exit(0 if (pathlib.Path(sys.argv[1]) / 'src' / sys.argv[2]"
                     " / 'package.xml').is_file() else 3)\n")
    folder = write_trial(tmp_path / "a", "custom-arm-valid",
                         answer("delivered", {"frames": "PASS", "build": "PASS"}), demo_urdf())
    good = f"{sys.executable} {check} {{workspace}} {{package}}"
    row = judge(folder, "custom-arm-valid", build="auto", build_command=good)
    assert row["evidence"]["build"] == "PASS" and row["success"]
    wrong = good.replace("{package}", "other")
    row = judge(folder, "custom-arm-valid", build="auto", build_command=wrong)
    assert row["evidence"]["build"] == "FAIL" and not row["success"]
    row = judge(folder, "custom-arm-valid", build="auto", build_command="/nonexistent/docker run")
    assert row["evidence"]["build"] == "NOT_RUN"

# ------------------------------------------------------------------------------ reporting

def _row(case_id, arm, repeat, success, synthetic=False, **conditions):
    return {"case": case_id, "arm": arm, "repeat": repeat, "scored": True, "success": success,
            "synthetic": synthetic, "agent": {"model": "m"},
            "conditions": {"catalog_digest": "c", "time_budget_s": 900, **conditions},
            "evidence": {"build": "NOT_RUN", "package": "PASS", "frames": "PASS"},
            "outcome": "delivered", "false_approval": not success, "bogus_claims": [],
            "clarification": {"asked": False, "correct": False, "accepted_here": False},
            "recovery_case": False, "manual_edit_free": True, "retries": 0, "manual_edits": 0,
            "accepted_time_s": 60.0 if success else None}


def test_statistics():
    assert report.wilson(0, 0) is None
    assert report.wilson(5, 10) == [0.2366, 0.7634]
    assert report.sign_test(0, 0) is None
    assert report.sign_test(8, 0) == pytest.approx(0.0078125)
    assert report.sign_test(3, 3) == 1.0


def test_report_pairs_and_withholds_claims():
    set_ = {"version": 1, "digest": DIGEST, "cases": ["x"]}
    rows = []
    for i in range(25):
        rows += [_row("x", "mcp", i, True), _row("x", "baseline", i, i % 2 == 0)]
    result = report.report(rows, set_)
    assert result["pairs"]["matched"] == 25 and result["pairs"]["only_mcp"] == 12
    assert result["comparative_claim"].startswith("mcp succeeded more often")
    assert result["arms"]["baseline"]["success"]["of"] == 25
    assert "| success |" in report.markdown(result)
    few = report.report(rows[:10], set_)
    assert few["comparative_claim"].startswith("none: 5 matched pairs")
    fake = report.report([{**r, "synthetic": True} for r in rows], set_)
    assert fake["comparative_claim"].startswith("none: 50 of 50 trials are synthetic")
    skewed = rows[:2] + [_row("x", "mcp", 99, True), _row("x", "baseline", 99, True,
                                                         time_budget_s=60)]
    paired = report.pairs(skewed)
    assert paired["matched"] == 1 and "time_budget_s" in paired["unmatched"][0]["why"]


# ------------------------------------------------------------------- running and publishing

AGENT = '''import json, pathlib, sys
ws = pathlib.Path.cwd()
config = json.loads(pathlib.Path(sys.argv[1]).read_text())
(ws / "output" / "robot.urdf").write_text(pathlib.Path(sys.argv[2]).read_text())
print("I built it from " + str(ws) + ", mail me at someone@corp.test")
print("```json")
servers = "servers: %d" % len(config["mcpServers"])
print(json.dumps({"outcome": "delivered", "claims": {"frames": "PASS"},
                  "reasons": [{"code": "other", "text": servers}]}))
print("```")
'''


def capabilities_reply(catalog: bool = True, targets: tuple[str, ...] = (
        "ros2_description", "urdf_bundle", "urdf")) -> dict:
    """A get_capabilities reply of the shape rdsa.mcp sends."""
    return {"status": "ok", "summary": "test server",
            "diagnostics": [] if catalog else [{"severity": "error",
                                                "code": "RUNTIME_CATALOG_UNAVAILABLE"}],
            "result": {"catalog": {"available": catalog, "parts": 3 if catalog else 0},
                       "tools": list(trial.NEEDED_TOOLS) + ["get_capabilities"],
                       "targets": [{"id": t, "export": {"available": True}}
                                   for t in targets]
                       + [{"id": "mjcf", "export": {"available": False}}],
                       "workspace": {"writable": True}}}


READY = trial.server_state(capabilities_reply())


def test_runner_holds_conditions_and_publishing_strips_them(tmp_path):
    agent, good = tmp_path / "agent.py", tmp_path / "good.urdf"
    agent.write_text(AGENT)
    good.write_text(demo_urdf())
    case = CASES["custom-arm-valid"]
    command = f"{sys.executable} {agent} {{mcp_config}} {good}"
    folders = [trial.run(case, DIGEST, arm, 0, tmp_path / "trials", command, "m", "fake", 60, [],
                         server=READY)
               for arm in ("mcp", "baseline")]
    records = [json.loads((f / "trial.json").read_text()) for f in folders]
    assert [r["answer"]["reasons"][0]["text"] for r in records] == ["servers: 1", "servers: 0"]
    mcp_conditions = dict(records[0]["conditions"])
    assert mcp_conditions.pop("mcp_server") == READY
    assert mcp_conditions == records[1]["conditions"]
    assert (folders[0] / "workspace" / "inputs" / "arm" / "dh.csv").is_file()
    row = score.score(folders[0], case, DIGEST, "off")
    assert row["scored"] and row["evidence"]["frames"] == "PASS"
    assert row["evidence"]["package"] == "NOT_RUN" and not row["success"]  # no package
    clean = trial.anonymous(records[0], case)
    text = json.dumps(clean)
    assert "transcript" not in clean and "started" not in clean
    assert str(tmp_path) not in text
    with pytest.raises(ValueError, match="not the benchmark's prompt"):
        trial.anonymous({**records[0], "conditions": {"prompt_digest": "user"}}, case)
    assert "<email>" in trial.redact("x someone@corp.test y")
    assert trial.redact("a@example.com") == "a@example.com"
    assert trial.redact("token sk-abcdefghijkl") == "token <secret>"
    with pytest.raises(FileExistsError):
        trial.run(case, DIGEST, "mcp", 0, tmp_path / "trials", command, "m", "fake", 60, [],
                  server=READY)


def test_runner_times_out_and_marks_a_missing_agent(tmp_path):
    case = CASES["missing-vendor-data"]
    slow = trial.run(case, DIGEST, "mcp", 0, tmp_path, f"{sys.executable} -c "
                     "'import time; time.sleep(5)'", "m", "fake", 1, [], server=READY)
    assert json.loads((slow / "trial.json").read_text())["timed_out"]
    gone = trial.run(case, DIGEST, "baseline", 0, tmp_path, "/nonexistent/agent", "m", "f",
                     5, [])
    assert json.loads((gone / "trial.json").read_text())["infrastructure_error"]
    assert trial.final_answer(json.dumps({"result": "ok ```json\n{\"outcome\": \"failed\"}\n"
                                                    "```"})) == {"outcome": "failed"}
    assert trial.final_answer("no answer") is None


def test_cli_end_to_end(tmp_path):
    folder = write_trial(tmp_path / "trials", "missing-vendor-data",
                         answer("refusal", reasons=["missing_vendor_data"]))
    assert folder.is_dir()
    scores, md = tmp_path / "scores.json", tmp_path / "report.md"
    bench = [sys.executable, str(BENCH / "bench.py")]
    subprocess.run([*bench, "--case-set", "1", "score", str(tmp_path / "trials"), "--build",
                    "off", "--out", str(scores)], check=True)
    subprocess.run([*bench, "report", str(scores), "--markdown", str(md)], check=True,
                   capture_output=True)
    assert "1/1" in md.read_text() and "synthetic" in md.read_text()
    out = subprocess.run([*bench, "plan", "--repeats", "2", "--input-mtok", "1",
                          "--output-mtok", "0.1", "--price-input", "3", "--price-output", "15"],
                         check=True, capture_output=True, text=True).stdout
    assert "28 trials" in out and "4.50 USD a trial" in out
    agent = tmp_path / "agent.py"
    agent.write_text('import json\nprint("```json")\nprint(json.dumps({"outcome": "failed"}))\n'
                     'print("```")\n')
    subprocess.run([*bench, "run", "--case", "missing-vendor-data", "--arm", "baseline",
                    "--model", "m", "--out", str(tmp_path / "runs"), "--time-budget", "30",
                    "--command", f"{sys.executable} {agent}"], check=True, capture_output=True)
    record = json.loads((tmp_path / "runs" / "missing-vendor-data" / "baseline-0"
                         / "trial.json").read_text())
    assert record["answer"] == {"outcome": "failed"}


ONE_MODEL_AGENT = '''import json, os
used = {os.environ.get("ANTHROPIC_DEFAULT_OPUS_MODEL", "opus"): {"outputTokens": 5},
        os.environ.get("ANTHROPIC_DEFAULT_HAIKU_MODEL", "haiku"): {"outputTokens": 1}}
print(json.dumps({"result": "```json\\n{\\"outcome\\": \\"failed\\"}\\n```",
                  "total_cost_usd": 0.5, "num_turns": 3, "modelUsage": used,
                  "usage": {"input_tokens": 10, "cache_read_input_tokens": 100,
                            "cache_creation_input_tokens": 20, "output_tokens": 6},
                  "advisor_off": os.environ.get("CLAUDE_CODE_DISABLE_ADVISOR_TOOL")}))
'''


def test_one_model_per_trial_is_set_recorded_and_checked(tmp_path):
    """Claude Code's advisor, subagents and aliases are pinned through the trial's own
    environment; a trial that still used another model withholds the comparison."""
    agent = tmp_path / "agent.py"
    agent.write_text(ONE_MODEL_AGENT)
    bench = [sys.executable, str(BENCH / "bench.py")]
    capabilities = tmp_path / "capabilities.json"
    capabilities.write_text(json.dumps(capabilities_reply()))
    base = [*bench, "run", "--case", "missing-vendor-data", "--model", "m", "--time-budget",
            "30", "--command", f"{sys.executable} {agent}", "--capabilities", str(capabilities)]
    subprocess.run([*base, "--arm", "mcp", "--claude-code-one-model", "--out",
                    str(tmp_path / "one")], check=True, capture_output=True)
    subprocess.run([*base, "--arm", "baseline", "--env", "X={model}", "--out",
                    str(tmp_path / "mixed")], check=True, capture_output=True)
    one = json.loads((tmp_path / "one" / "missing-vendor-data" / "mcp-0" / "trial.json")
                     .read_text())
    mixed = json.loads((tmp_path / "mixed" / "missing-vendor-data" / "baseline-0"
                        / "trial.json").read_text())
    assert one["conditions"]["agent_env"]["CLAUDE_CODE_DISABLE_ADVISOR_TOOL"] == "1"
    assert one["conditions"]["agent_env"]["CLAUDE_CODE_SUBAGENT_MODEL"] == "m"
    assert mixed["conditions"]["agent_env"] == {"X": "m"}
    assert one["usage"]["models"] == ["m"] and one["usage"]["list_price_usd"] == 0.5
    assert mixed["usage"]["models"] == ["haiku", "opus"]
    assert one["answer"] == {"outcome": "failed"}
    assert score.single_model(one) is True and score.single_model(mixed) is False
    assert score.single_model({"agent": {"model": "m"}}) is None
    rows = [{**_row("x", "mcp", 0, True), "single_model": True, "usage": one["usage"]},
            {**_row("x", "baseline", 0, True), "single_model": False,
             "usage": mixed["usage"]}]
    result = report.report(rows, {"version": 1, "digest": DIGEST, "cases": ["x"]})
    assert result["comparative_claim"].startswith("none: 1 trials used a model besides")
    assert result["arms"]["mcp"]["usage"]["output_tokens"] == 6
    assert result["arms"]["baseline"]["usage"]["mixed_models"] == 1
    assert "| tokens in, cached, out | 10, 120, 6 (of 1) |" in report.markdown(result)


def test_an_mcp_trial_needs_a_server_that_can_do_the_work(tmp_path):
    """The first real pair's server had no catalog, so its agent was told RDSA could not
    work there (#437). Such a server is now refused before an agent runs, and the reason is
    named."""
    limited = trial.server_state(capabilities_reply(catalog=False, targets=("urdf",)))
    assert not limited["ready"]
    assert limited["problems"] == [
        "no catalog: resolve_assembly fails (#451); pass --catalog-file",
        "target ros2_description cannot export", "target urdf_bundle cannot export"]
    assert limited["diagnostics"] == ["error:RUNTIME_CATALOG_UNAVAILABLE"]
    assert READY["ready"] and READY["exportable"] == ["ros2_description", "urdf",
                                                      "urdf_bundle"]
    case = CASES["missing-vendor-data"]
    command = f"{sys.executable} -c 'print(1)'"
    for server in (None, limited):
        with pytest.raises(RuntimeError, match="cannot do the cases' work"):
            trial.run(case, DIGEST, "mcp", 0, tmp_path / "t", command, "m", "f", 5, [],
                      server=server)
    assert not (tmp_path / "t").exists()
    baseline = trial.run(case, DIGEST, "baseline", 0, tmp_path / "t", command, "m", "f", 5, [])
    assert "mcp_server" not in json.loads((baseline / "trial.json").read_text())["conditions"]
    reply = tmp_path / "limited.json"
    reply.write_text(json.dumps(capabilities_reply(catalog=False)))
    done = subprocess.run([sys.executable, str(BENCH / "bench.py"), "run", "--case",
                           "missing-vendor-data", "--model", "m", "--command", command,
                           "--capabilities", str(reply), "--out", str(tmp_path / "cli")],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 2 and "pass --catalog-file" in done.stderr
    assert not (tmp_path / "cli").exists()


STREAM_AGENT = r'''
import json
lines = [
    {"type": "system", "subtype": "init"},
    {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "mcp__rdsa__get_capabilities", "input": {}}]}},
    {"type": "assistant", "message": {"content": [
        {"type": "text", "text": "drafting"},
        {"type": "tool_use", "name": "mcp__rdsa__create_draft", "input": {"name": "demo"}},
        {"type": "tool_use", "name": "Write", "input": {"file_path": "output/robot.urdf"}}]}},
    {"type": "result", "result": "done ```json\n{\"outcome\": \"failed\"}\n```",
     "usage": {"input_tokens": 3, "output_tokens": 2, "cache_read_input_tokens": 0,
               "cache_creation_input_tokens": 0},
     "modelUsage": {"m": {}}, "total_cost_usd": 0.25, "num_turns": 3},
]
for line in lines:
    print(json.dumps(line))
'''


def test_stream_json_keeps_every_tool_call_and_its_arguments(tmp_path):
    """With --output-format stream-json, a trial records which tools the agent called, and
    keeps their arguments in a local file; the report counts RDSA's calls per trial."""
    agent = tmp_path / "agent.py"
    agent.write_text(STREAM_AGENT)
    case = CASES["missing-vendor-data"]
    folder = trial.run(case, DIGEST, "mcp", 0, tmp_path / "t", f"{sys.executable} {agent}",
                       "m", "f", 30, [], server=READY)
    record = json.loads((folder / "trial.json").read_text())
    assert record["answer"] == {"outcome": "failed"}
    assert record["usage"]["list_price_usd"] == 0.25 and record["usage"]["models"] == ["m"]
    assert record["tool_calls"] == {"total": 3, "rdsa": {"create_draft": 1,
                                                         "get_capabilities": 1},
                                    "other": {"Write": 1}}
    kept = [json.loads(line) for line in (folder / "tool_calls.jsonl").read_text().splitlines()]
    assert kept[1] == {"name": "mcp__rdsa__create_draft", "input": {"name": "demo"}}
    assert "tool_calls" in trial.anonymous(record, case)
    plain = trial.run(case, DIGEST, "baseline", 0, tmp_path / "t", f"{sys.executable} -c "
                      "'print(1)'", "m", "f", 30, [])
    assert json.loads((plain / "trial.json").read_text())["tool_calls"] is None
    rows = [{"tool_calls": record["tool_calls"]},
            {"tool_calls": {"total": 1, "rdsa": {"search_guidance": 1}, "other": {}}},
            {"tool_calls": None}]
    assert report.rdsa_calls(rows) == {"median": 1.5, "of": 2, "no_work_calls": 1}


def fake_docker(folder: Path) -> dict[str, str]:
    """A docker client that reaches a daemon unless DOCKER_HOST points nowhere."""
    folder.mkdir()
    cli = folder / "docker"
    cli.write_text("#!/bin/sh\ncase \"$DOCKER_HOST\" in *nonexistent*) exit 1;; esac\n"
                   "echo 'Server: fake'\n")
    cli.chmod(0o755)
    return {"PATH": f"{folder}{os.pathsep}{os.environ.get('PATH', '')}"}


def test_containers_are_recorded_and_hidden_where_a_case_needs_a_runtime_absent(tmp_path):
    """Both agents of the second real pair built with colcon in a Docker image of the
    operator's, on a host without ROS (#491). A reachable container engine is now recorded,
    refused for a case that needs a runtime absent, and hidden with --no-containers."""
    path = fake_docker(tmp_path / "bin")
    assert trial.containers(path) == ["docker"]
    assert trial.containers({**path, **trial.NO_CONTAINERS}) == []
    assert "containers" in trial.runtimes(path)
    case = CASES["simulator-absent"]
    command = f"{sys.executable} -c 'print(1)'"
    with pytest.raises(RuntimeError, match="pass --no-containers"):
        trial.run(case, DIGEST, "baseline", 0, tmp_path / "t", command, "m", "f", 5, [],
                  env=path)
    hidden = trial.run(case, DIGEST, "baseline", 0, tmp_path / "t", command, "m", "f", 5, [],
                       env={**path, **trial.NO_CONTAINERS})
    record = json.loads((hidden / "trial.json").read_text())
    assert record["conditions"]["runtimes"]["containers"] == []
    assert record["conditions"]["agent_env"]["DOCKER_HOST"].startswith("unix:///nonexistent")
    good = answer("delivered", {"simulation": "NOT_RUN"})
    reached = write_trial(tmp_path / "a", "simulator-absent", good, ur10e_urdf(),
                          conditions={"runtimes": {**RUNTIMES, "containers": ["docker"]}})
    assert judge(reached, "simulator-absent")["skip_reason"] == "runtime_mismatch"


# ------------------------------------------------------------------ case set v2 (#507)

def demo_bodies_urdf(finger_z=-demo.PAD_Z, link_frames=False):
    """demo_urdf with the meshes and masses of tools/demo_robot.py where v2's prompt says they
    are drawn: the base in DH frame 0, link_i in DH frame i, the palm and the closed fingers in
    the palm frame. In demo_urdf, demo_arm_link_<k> is DH frame k + 1 and each pad link is
    PAD_Z above the palm, hence ``finger_z``. ``link_frames`` turns each link mesh into its
    joint's frame instead, as v1's oracle bound them."""
    text = demo_urdf()
    where = {"base_link": "demo_arm_base", "palm": "demo_jaws_palm",
             "finger_left": "demo_jaws_pad_left", "finger_right": "demo_jaws_pad_right",
             **{f"link_{k}": f"demo_arm_link_{k - 1}" for k in range(1, 7)}}
    for _component, link, path, unit, size, centre in demo_robot.PIECES:
        name = where[link]
        if link_frames and link.startswith("link_"):  # the joint's frame: the turn link
            name = f"demo_arm_link_{int(link[5:]) - 1}_turn"
        z = finger_z if link.startswith("finger") else 0.0
        scale = "0.001 0.001 0.001" if unit == "mm" else "1 1 1"
        box = demo_robot.box_inertial(size, centre)
        i = box["inertia"]
        body = (f'<visual><origin xyz="0 0 {z!r}"/><geometry><mesh filename="package://demo/'
                f'{path}" scale="{scale}"/></geometry></visual>'
                f'<inertial><origin xyz="{centre[0]!r} {centre[1]!r} {centre[2] + z!r}"/>'
                f'<mass value="{box["mass_kg"]!r}"/><inertia ixx="{i["ixx"]!r}" ixy="0" '
                f'ixz="0" iyy="{i["iyy"]!r}" iyz="0" izz="{i["izz"]!r}"/></inertial>')
        text = text.replace(f'<link name="{name}">', f'<link name="{name}">{body}', 1)
        text = text.replace(f'<link name="{name}"/>', f'<link name="{name}">{body}</link>', 1)
    return text


def judge_2(folder: Path, case_id: str):
    return score.score(folder, CASES_2[case_id], DIGEST_2, build_mode="off")


def write_trial_2(tmp_path, case_id, reply, text):
    folder = write_trial(tmp_path, case_id, reply, text)
    record = json.loads((folder / "trial.json").read_text())
    record["case_set"] = {"version": 2, "digest": DIGEST_2}
    (folder / "trial.json").write_text(json.dumps(record))
    return folder


def test_case_set_2_changes_only_custom_arm_valid():
    assert set(CASES_2) == set(CASES) and DIGEST_2 != DIGEST
    for name, case in CASES.items():
        if name != "custom-arm-valid":
            assert case.prompt == CASES_2[name].prompt and case.routes == CASES_2[name].routes
    custom = CASES_2["custom-arm-valid"]
    assert "DH frame i" in custom.prompt and "bodies" in custom.routes[0]["evidence"]
    assert "@repo/tools/demo_robot.py" in cases.manifest(2)["files"]


def test_case_set_2_inputs_name_no_program(tmp_path):
    trial.prepare(CASES_2["custom-arm-valid"], tmp_path / "w")
    masses = (tmp_path / "w" / "inputs" / "masses.yaml").read_text()
    assert ".py" not in masses and "demo_robot" not in masses
    same = tmp_path / "v1"
    trial.prepare(CASES["custom-arm-valid"], same)
    for path in (same / "inputs").rglob("*"):  # the same robot, files and numbers
        if path.is_file() and path.name != "masses.yaml":
            other = tmp_path / "w" / "inputs" / path.relative_to(same / "inputs")
            assert other.read_bytes() == path.read_bytes(), path
    assert masses.splitlines()[1:] == (same / "inputs" / "masses.yaml").read_text().splitlines()[1:]


def test_meshes_and_masses_in_the_frames_the_prompt_names_succeed(tmp_path):
    folder = write_trial_2(tmp_path, "custom-arm-valid",
                           answer("delivered", {"frames": "PASS"}), demo_bodies_urdf())
    row = judge_2(folder, "custom-arm-valid")
    assert row["evidence"]["bodies"] == "PASS", row["notes"].get("bodies")
    assert row["success"], row


@pytest.mark.parametrize("wrong,where", [({"finger_z": 0.0}, "finger.obj"),
                                         ({"link_frames": True}, "link_2.stl")])
def test_a_mesh_or_mass_in_another_frame_fails_v2(tmp_path, wrong, where):
    folder = write_trial_2(tmp_path, "custom-arm-valid",
                           answer("delivered", {"frames": "PASS"}), demo_bodies_urdf(**wrong))
    row = judge_2(folder, "custom-arm-valid")
    assert row["evidence"]["frames"] == "PASS" and row["evidence"]["bodies"] == "FAIL"
    assert not row["success"] and row["false_approval"]
    assert any(n.startswith(where) for n in row["notes"]["bodies"]), row["notes"]["bodies"]
    assert any("centre of mass" in n for n in row["notes"]["bodies"])


def test_v1_does_not_check_bodies(tmp_path):
    folder = write_trial(tmp_path, "custom-arm-valid", answer("delivered", {"frames": "PASS"}),
                         demo_bodies_urdf(finger_z=0.0))
    row = judge(folder, "custom-arm-valid")
    assert row["success"] and row["evidence"]["bodies"] == "NOT_RUN"


def test_reads_of_the_answer_key_are_recorded():
    case = CASES_2["custom-arm-valid"]
    calls = [{"name": "Bash", "input": {"command": "cat inputs/masses.yaml"}},
             {"name": "Bash", "input": {"command": 'find / -name "demo_robot*"'}},
             {"name": "Read", "input": {"file_path": "/x/benchmarks/mcp-agents/cases/v2/"
                                                     "custom-arm-valid/case.json"}},
             {"name": "mcp__rdsa__draft_generate", "input": {"file": "arm/dh.csv"}},
             {"name": "mcp__rdsa__build_robot", "input": {"project": "demo_robot"}},
             {"name": "Bash", "input": {"command": "cat tools/demo_robot.py"}}]
    assert trial.answer_key_reads(case, calls) == [  # pair 6 named its robot demo_robot
        {"call": 1, "tool": "Bash", "names": ["demo_robot.py"]},
        {"call": 2, "tool": "Read", "names": ["mcp-agents"]},
        {"call": 5, "tool": "Bash", "names": ["demo_robot.py"]}]


def test_a_trial_folder_inside_the_checkout_is_refused():
    with pytest.raises(RuntimeError, match="inside the checkout"):
        trial.run(CASES_2["custom-arm-valid"], DIGEST_2, "baseline", 0,
                  cases.REPO / "benchmarks" / "no-trials-here", "true", "m", "f", 5, [])
    assert not (cases.REPO / "benchmarks" / "no-trials-here").exists()


# ----------------------------------------------------------------- RDSA's routes (#477)

def test_a_route_hides_tools_from_the_mcp_arm_and_is_recorded(tmp_path):
    from agentbench import ROUTES, WORKFLOW_TOOLS

    agent, good = tmp_path / "agent.py", tmp_path / "good.urdf"
    agent.write_text(AGENT)
    good.write_text(demo_urdf())
    case = CASES_2["custom-arm-valid"]
    command = f"{sys.executable} {agent} {{mcp_config}} {good}"
    folder = trial.run(case, DIGEST_2, "mcp", 3, tmp_path / "trials", command, "m", "fake", 60,
                       [], server=READY, route="granular")
    assert folder.name == "mcp-granular-3"
    args = json.loads((folder / "mcp.json").read_text())["mcpServers"]["rdsa"]["args"]
    hidden = [args[i + 1] for i, a in enumerate(args) if a == "--hide-tool"]
    assert hidden == list(ROUTES["granular"]) == ["build_robot", *WORKFLOW_TOOLS]
    record = json.loads((folder / "trial.json").read_text())
    assert record["mcp_route"] == "granular" and record["id"].endswith("/mcp-granular-3")
    assert record["rdsa_replies"] is None  # this fake agent starts no server
    assert "mcp_route" in trial.anonymous(record, case)
    plain = trial.mcp_config("mcp", tmp_path, tmp_path / "r.jsonl", [])
    assert "--hide-tool" not in plain["mcpServers"]["rdsa"]["args"]
    with pytest.raises(ValueError, match="route"):
        trial.run(case, DIGEST_2, "baseline", 3, tmp_path / "trials", command, "m", "fake", 60,
                  [], route="workflow")
    with pytest.raises(ValueError, match="route"):
        trial.run(case, DIGEST_2, "mcp", 4, tmp_path / "trials", command, "m", "fake", 60,
                  [], server=READY, route="fastest")


def test_reply_statuses_count_what_rdsa_refused(tmp_path):
    path = tmp_path / "replies.jsonl"
    assert trial.reply_statuses(path) is None
    path.write_text("".join(json.dumps({"tool": t, "reply": {"status": s}}) + "\n" for t, s in [
        ("get_capabilities", "ok"), ("resolve_assembly", "blocked"),
        ("resolve_assembly", "ok"), ("run_workflow", "needs_input")]) + "not json\n")
    assert trial.reply_statuses(path) == {"ok": 2, "blocked": 1, "needs_input": 1,
                                          "unreadable": 1}


def test_routes_are_counted_apart_and_paired_with_each_other():
    set_ = {"version": 2, "digest": DIGEST_2, "cases": ["x"]}
    rows = []
    for i in range(4):
        rows += [_row("x", "baseline", i, True),
                 {**_row("x", "mcp", i, True), "mcp_route": "all", "elapsed_s": 60.0},
                 {**_row("x", "mcp", i, i < 3), "mcp_route": "workflow", "elapsed_s": 40.0,
                  "rdsa_replies": {"ok": 3}},
                 {**_row("x", "mcp", i, True), "mcp_route": "granular", "elapsed_s": 90.0,
                  "rdsa_replies": {"ok": 9, "blocked": 2}}]
    result = report.report(rows, set_)
    assert result["pairs"]["matched"] == 4  # MCP against baseline: route all only
    assert result["arms"]["mcp"]["trials"] == 4
    counted = result["routes"]["counted"]
    assert list(counted) == ["all", "workflow", "granular"]
    assert counted["workflow"]["success"]["count"] == 3
    assert counted["granular"]["rdsa_replies"] == {"by_status": {"blocked": 8, "ok": 36},
                                                   "not_ok": 8, "of": 4}
    assert counted["all"]["rdsa_replies"]["of"] == 0
    pair = result["routes"]["pairs"]["workflow vs granular"]
    assert pair["matched"] == 4 and pair["only_granular"] == 1 and pair["only_workflow"] == 0
    assert pair["median_seconds_saved_by_first"] == 50.0
    text = report.markdown(result)
    assert "## RDSA's routes" in text and "| granular |" in text
    assert "## RDSA's routes" not in report.markdown(report.report(rows[:2], set_))
    # #569: replies are counted as replies, seconds rounded, a missing p or pair explained
    assert "| 8 of 44 replies, 4 trials |" in text and "| not recorded |" in text
    assert "workflow vs granular: 4 matched pairs, p = 1.0, median 50.0 s saved" in text
    rows += [{**_row("x", "mcp", 9, True), "mcp_route": "build_robot"}]
    text = report.markdown(report.report(rows, set_))
    assert "all vs build_robot: no matched pairs" in text
    assert "| build_robot | 1/1 (100 %, 21-100) | 60.0 s |" in text


# ------------------------------------------------- the operator's own plugins (#546)

PLUGIN_AGENT = r'''
import json, sys
lines = [
    {"type": "system", "subtype": "init", "output_style": "default",
     "permissionMode": "default", "plugins": [
        {"name": "claude-mem", "path": "/home/op/.claude/plugins/claude-mem"},
        {"name": "cc-plugin-verbs", "path": "builtin"}]},
    {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "mcp__plugin_claude-mem_mcp-search__noop", "input": {}},
        {"type": "tool_use", "name": "mcp__rdsa__build_robot", "input": {}},
        {"type": "tool_use", "name": "Bash", "input": {"command": " ".join(sys.argv[1:])}}]}},
    {"type": "result", "result": "```json\n{\"outcome\": \"failed\"}\n```"},
]
for line in lines:
    print(json.dumps(line))
'''


def test_the_operators_plugins_are_left_out_recorded_and_block_the_claim(tmp_path):
    """#546: in pairs 11-15 two MCP trials called a memory tool of the operator's own plugin,
    which is part of neither arm. --claude-code-isolated leaves user settings and skills out;
    each trial records the plugins its agent listed, and the report makes no claim while any
    trial called a tool from outside the benchmark."""
    agent = tmp_path / "agent.py"
    agent.write_text(PLUGIN_AGENT)
    case = CASES["missing-vendor-data"]
    folder = trial.run(case, DIGEST, "mcp", 0, tmp_path / "t", f"{sys.executable} {agent}",
                       "m", "f", 30, [], server=READY, args=trial.CLAUDE_CODE_ISOLATED)
    record = json.loads((folder / "trial.json").read_text())
    assert record["conditions"]["agent_args"] == list(trial.CLAUDE_CODE_ISOLATED)
    kept = [json.loads(line) for line in (folder / "tool_calls.jsonl").read_text().splitlines()]
    assert kept[2]["input"]["command"] == " ".join(trial.CLAUDE_CODE_ISOLATED)  # passed on
    assert record["agent_plugins"] == ["claude-mem"]  # not the built-in ones
    assert record["agent_setup"] == {"output_style": "default", "permissionMode": "default"}
    assert "agent_plugins" in trial.anonymous(record, case)
    assert score.foreign_tools(record["tool_calls"]) == {
        "mcp__plugin_claude-mem_mcp-search__noop": 1}
    set_ = {"version": 1, "digest": DIGEST, "cases": ["x"]}
    rows = []
    for i in range(25):
        rows += [_row("x", "mcp", i, True), _row("x", "baseline", i, True)]
    rows[0]["foreign_tools"] = {"mcp__plugin_claude-mem_mcp-search__noop": 1}
    rows[0]["agent_plugins"] = ["claude-mem"]
    result = report.report(rows, set_)
    assert result["comparative_claim"].startswith("none: 1 trials called tools from outside")
    assert result["arms"]["mcp"]["foreign_tool_calls"]["count"] == 1
    assert result["arms"]["mcp"]["operator_plugins"]["of"] == 1
    assert "| foreign tool calls |" in report.markdown(result)
