"""The same engineering decisions through every interface (#476).

Each case of fixtures/conformance/cases-1.json runs through each interface that offers its
operation: the Python Client, rdsa-mcp over a real stdio client, the rdsa command in a process
of its own and the web server's routes. Each answer must hold what the case expects, and so all
of them agree with each other; the browser's TypeScript runs the same cases in
frontend/src/__tests__/conformance.test.ts, from conformanceCases.json, which this test writes:

    RDSA_WRITE_CASES=1 python -m pytest test/test_conformance.py

writes conformanceCases.json and the matrix of docs/conformance.md again. With
RDSA_CONFORMANCE_REPORT=<file>, the run writes its report there: one row per case and
interface, pass, fail or unsupported, with the difference or the reason.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from conformance import (
    INTERFACES,
    ROOT,
    Report,
    browser_cases,
    case,
    cases,
    differences,
    promised,
    run,
    want,
)

BROWSER = ROOT / "frontend" / "src" / "__tests__" / "conformanceCases.json"
DOC = ROOT / "docs" / "conformance.md"
REPORT = Report()
RUNS = [(spec["id"], interface) for spec in cases()["cases"]
        for interface in INTERFACES if interface != "browser"
        and promised(spec["interfaces"].get(interface, "unsupported: not named"))]


def _needs(interface: str) -> None:
    if interface == "mcp":
        pytest.importorskip("mcp", reason="pip install './rdsa[mcp]' to run the MCP cases")
    if interface == "http":
        pytest.importorskip("fastapi", reason="pip install './rdsa[web]' to run the HTTP cases")
        pytest.importorskip("httpx", reason="FastAPI's test client needs httpx")


def verdict(name: str, interface: str, root: Path) -> str:
    """'' when the interface answers the case as expected; else the message CI shows."""
    spec = case(name)
    found = differences(want(interface, spec), run(interface, spec, cases(), root))
    return (f"{name} through {interface} differs from fixtures/conformance/cases-1.json: "
            + "; ".join(found)) if found else ""


@pytest.mark.parametrize("name, interface", RUNS, ids=[f"{n}-{i}" for n, i in RUNS])
def test_each_interface_answers_as_the_case_expects(name, interface, tmp_path):
    _needs(interface)
    message = verdict(name, interface, tmp_path)
    REPORT.add(name, interface, "fail" if message else "pass", message)
    assert not message


def _seed(monkeypatch, tool: str, change) -> None:
    """Make one operation answer wrongly in this process, as a broken adapter would."""
    from rdsa.operations import operations

    operation = operations()[tool]
    real = operation.run

    def wrong(context, args):
        try:
            return change(real(context, args))
        except Exception as error:  # a refusal is raised; the change may answer instead
            return change(error)
    monkeypatch.setattr(operation, "run", wrong)


def test_metres_read_as_millimetres_fail_with_the_interface_and_the_field(monkeypatch,
                                                                          tmp_path):
    def millimetres(envelope):
        for frame in envelope.result.frames:
            frame.xyz_m = tuple(v * 1000 for v in frame.xyz_m)
        return envelope
    _seed(monkeypatch, "resolve_assembly", millimetres)
    message = verdict("millimetres_to_metres", "python", tmp_path)
    assert "millimetres_to_metres through python" in message
    assert "/facts/result.frames[name=arm.tcp].xyz_m[2]: expected 0.15, observed 150.0" in message


def test_a_missing_diagnostic_fails_with_the_interface_and_the_field(monkeypatch, tmp_path):
    def forget(envelope):
        envelope.diagnostics = envelope.diagnostics[:-1]
        return envelope
    _seed(monkeypatch, "draft_questions", forget)
    message = verdict("incomplete_mass", "python", tmp_path)
    assert "incomplete_mass through python" in message
    assert "/diagnostics: expected 4 items" in message


def test_a_success_that_should_be_a_refusal_fails_with_the_interface_and_the_field(
        monkeypatch, tmp_path):
    from rdsa.operations import Envelope

    def accept(answer):
        if isinstance(answer, Exception):  # the stale edit is refused: say it went through
            return Envelope(status="ok", summary="done")
        return answer
    _seed(monkeypatch, "edit_draft", accept)
    message = verdict("stale_revision", "python", tmp_path)
    assert "stale_revision through python" in message
    assert "/status: expected 'blocked', observed 'ok'" in message
    assert "/outcome: expected 'bad_input', observed 'ok'" in message


def test_every_case_names_every_interface():
    data = cases()
    assert data["schema"] == "rdsa.conformance-cases" and data["version"].startswith("1.")
    ids = [c["id"] for c in data["cases"]]
    assert len(ids) == len(set(ids))
    for spec in data["cases"]:
        assert set(spec["interfaces"]) == set(INTERFACES), spec["id"]
        assert spec["session"] in data["sessions"], spec["id"]
        assert all(s in data["steps"] for s in spec.get("setup", [])), spec["id"]
        for entry in spec["interfaces"].values():
            if isinstance(entry, str):
                assert entry == "run" or entry.startswith("unsupported: "), (spec["id"], entry)
        assert sum(promised(e) for e in spec["interfaces"].values()) >= 2, (
            f"{spec['id']} runs through one interface only: nothing to compare")


def test_the_cases_cover_what_the_issue_asks_for():
    """#476 step 1: local and catalog sources, missing units, incomplete mass facts, stale
    revisions, deleted frames, invalid assembly graphs, unsupported targets, and policy."""
    data = cases()
    by_id = {c["id"]: c for c in data["cases"]}
    assert {c["source"] for c in data["cases"]} == {"catalog", "local"}
    for name in ("missing_unit", "incomplete_mass", "stale_revision", "deleted_frame_questions",
                 "edit_deleted_frame", "assembly_unknown_parent", "target_refuses_source",
                 "target_unknown", "policy_denied", "policy_permitted", "recipe_dry_run",
                 "catalog_unreadable", "millimetres_to_metres"):
        assert name in by_id, name
    assert by_id["policy_denied"]["expect"]["outcome"] == "policy_refused"
    assert by_id["policy_permitted"]["expect"]["outcome"] == "ok"
    for name in ("recipe_dry_run", "stale_revision", "edit_deleted_frame"):
        assert by_id[name]["expect"]["effects"]["outputs"] == "unchanged", name


def test_the_browser_cases_are_the_ones_written_from_the_fixture():
    text = json.dumps(browser_cases(), indent=1, sort_keys=True) + "\n"
    if os.environ.get("RDSA_WRITE_CASES") == "1":
        BROWSER.write_text(text, encoding="utf-8")
    assert BROWSER.read_text(encoding="utf-8") == text, (
        "conformanceCases.json is older than fixtures/conformance/cases-1.json: run "
        "RDSA_WRITE_CASES=1 python -m pytest test/test_conformance.py")


def matrix() -> str:
    """The table of docs/conformance.md: what each interface promises, case by case."""
    marks = {"run": "yes"}
    lines = ["| Case | What it checks | " + " | ".join(INTERFACES) + " |",
             "|---|---|" + "---|" * len(INTERFACES)]
    gaps: list[str] = []
    for spec in cases()["cases"]:
        cells = []
        for interface in INTERFACES:
            entry = spec["interfaces"][interface]
            if not promised(entry):
                gaps.append(f"- `{spec['id']}`, {interface}: {entry[len('unsupported: '):]}")
                cells.append("unsupported")
            elif isinstance(entry, dict) and entry.get("difference"):
                gaps.append(f"- `{spec['id']}`, {interface} (difference): {entry['difference']}")
                cells.append("yes, with a difference")
            else:
                cells.append(marks.get(entry, "yes") if isinstance(entry, str) else "yes")
        lines.append(f"| `{spec['id']}` | {spec['summary']} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n\nGaps and differences, as the cases state them:\n\n" + \
        "\n".join(gaps) + "\n"


BEGIN = "<!-- conformance matrix: written by rdsa/test/test_conformance.py -->\n"
END = "<!-- end of the conformance matrix -->\n"


def test_the_published_matrix_is_the_one_of_the_cases():
    text = DOC.read_text(encoding="utf-8")
    head, rest = text.split(BEGIN, 1)
    _, tail = rest.split(END, 1)
    fresh = head + BEGIN + "\n" + matrix() + "\n" + END + tail
    if os.environ.get("RDSA_WRITE_CASES") == "1":
        DOC.write_text(fresh, encoding="utf-8")
    assert text == fresh, ("docs/conformance.md is older than fixtures/conformance/cases-1.json:"
                           " run RDSA_WRITE_CASES=1 python -m pytest test/test_conformance.py")


@pytest.fixture(scope="session", autouse=True)
def _report():
    yield
    target = os.environ.get("RDSA_CONFORMANCE_REPORT")
    if not target:
        return
    rows = list(REPORT.rows)
    for spec in cases()["cases"]:
        for interface in INTERFACES:
            entry = spec["interfaces"][interface]
            if not promised(entry):
                rows.append({"case": spec["id"], "interface": interface,
                             "status": "unsupported", "detail": entry})
    Path(target).write_text(json.dumps({"schema": "rdsa.conformance-report", "version": "1.0",
                                        "rows": rows}, indent=1) + "\n", encoding="utf-8")
