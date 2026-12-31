"""The datasheet review through MCP, the Python client and the Designer's decision file (#420).

#288's integration acceptance: resolve the conflict, confirm the joint and show exactly which
claims still require measurement. The fixtures are those of test_datasheet.py: an invented arm,
a joint table, a two-page datasheet whose payload offset differs between pages, and the proposal
an agent wrote for it.
"""
from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import pytest
import yaml
from rdsa.api import Client
from rdsa.mcp import datasheet_tools as dt
from rdsa.privacy import DisclosurePolicy

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "rdsa_parts" / "catalog.yaml"
EXAMPLES = ROOT / "schemas/examples/datasheet"
MAPPING = {"component_column": "component", "property_column": "property",
           "value_column": "value", "unit_column": "unit", "qualifier_column": "qualifier",
           "text_column": "printed"}
J1 = "joints.j1.limit.velocity"


@pytest.fixture
def client(tmp_path) -> Client:
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    inputs.mkdir()
    outputs.mkdir()
    for name in ("agent-proposal.yaml", "datasheet.txt", "joint-table.csv"):
        shutil.copy(EXAMPLES / name, inputs / name)
    c = Client([CATALOG], inputs, outputs)
    assert c.call("create_draft", {"project": "rx2", "id": "rx2"}).status == "ok"
    arm = yaml.safe_load((EXAMPLES / "rx2_arm.yaml").read_text(encoding="utf-8"))
    made = c.call("edit_draft", {"project": "rx2", "expected_revision": 1, "edits": [
        {"op": "create", "path": "rx2", "value": arm}]})
    assert made.status == "ok", made.diagnostics
    c.inputs = inputs  # type: ignore[attr-defined]
    return c


def imported(c: Client) -> None:
    sheet = c.call("import_datasheet", {"project": "rx2", "file": "agent-proposal.yaml",
                                        "document": "datasheet.txt"})
    assert sheet.status == "ok", sheet.diagnostics
    assert sheet.result.locator_checks == {"pass": 4, "fail": 1}
    table = c.call("import_engineering_table", {"project": "rx2", "file": "joint-table.csv",
                                                "mapping": MAPPING, "id": "rx2_table",
                                                "name": "RX2 joint table"})
    assert table.status == "ok"
    assert {"DATASHEET_FORMULA_REJECTED", "DATASHEET_UNIT_MISSING",
            "DATASHEET_DUPLICATE_ROW"} <= {d.code for d in table.diagnostics}


def review(c: Client):
    answer = c.call("datasheet_review", {"project": "rx2", "component": "rx2"})
    assert answer.status == "ok"
    return answer.result


def one(result, prop: str, **match):
    found = [p for p in result.proposals if p.property == prop and all(
        getattr(p, k) == v for k, v in match.items())]
    assert len(found) == 1, found
    return found[0]


def test_resolve_the_conflict_confirm_the_joint_and_list_open_claims(client):
    imported(client)
    before = review(client)
    assert before.revision == 2
    near = one(before, "specs.payload", where="page 1")
    far = one(before, "specs.payload", where="page 2")
    assert far.id in near.conflicts and near.id in far.conflicts
    assert [d.code for d in before.conflicts] == ["DATASHEET_CONDITIONS_DISAGREE"]
    reasons = {(c.property, c.reason) for c in before.open_claims}
    assert ("specs.payload", "in_conflict") in reasons
    assert ("joints.j2.limit.velocity", "locator_failed") in reasons
    assert all(c.reason != "not_measured" for c in before.open_claims)  # nothing approved

    # Approving one payload alone is refused: the other disagrees.
    refused = client.call("decide_datasheet_values", {
        "project": "rx2", "component": "rx2", "expected_revision": 2,
        "review_sequence": before.sequence, "by": "Shah",
        "decisions": [{"proposal": far.id, "action": "approve"}]})
    assert refused.status != "ok"
    assert refused.diagnostics[0].code == "DATASHEET_REVIEW_CONFLICT"
    assert review(client).sequence == before.sequence  # nothing was recorded

    sheet_j1 = one(before, J1, extractor="example-agent")
    table_j1 = one(before, J1, extractor="rdsa.datasheet.table")
    request = {"project": "rx2", "component": "rx2", "expected_revision": 2,
               "review_sequence": before.sequence, "by": "Shah", "decisions": [
                   {"proposal": far.id, "action": "approve", "supersedes": [near.id],
                    "note": "page 2 load diagram governs"},
                   {"proposal": sheet_j1.id, "action": "approve"},
                   {"proposal": table_j1.id, "action": "reject", "note": "same value, "
                    "the datasheet is the cited source"}]}
    decided = client.call("decide_datasheet_values", request)
    assert decided.status == "ok", decided.diagnostics
    assert decided.result.revision == 3 and decided.result.changed == [J1]
    assert decided.result.statuses == {far.id: "approved", near.id: "superseded",
                                       sheet_j1.id: "approved", table_j1.id: "rejected"}
    opened = client.call("open_draft", {"project": "rx2"})
    assert opened.result.revision == 3

    # The same request again is an identical retry: nothing new.
    again = client.call("decide_datasheet_values", request)
    assert again.status == "ok" and again.result.reused
    assert review(client).sequence == decided.result.sequence

    after = review(client)
    assert after.conflicts == []
    claims = {(c.property, c.reason) for c in after.open_claims}
    assert (J1, "not_measured") in claims  # a datasheet maximum, not a measurement
    assert ("specs.payload", "not_measured") in claims
    assert ("joints.j2.limit.velocity", "locator_failed") in claims
    assert ("specs.reach", "undecided") in claims

    questions = client.call("draft_questions", {"project": "rx2", "component": "rx2"})
    asked = {d.path for d in questions.diagnostics}
    assert "rx2/joints/j1/limit/velocity" not in asked
    assert "rx2/joints/j2/limit/velocity" in asked  # its proposal cites the wrong page


def test_stale_review_and_revision_are_refused(client):
    imported(client)
    state = review(client)
    j1 = one(state, J1, extractor="example-agent")
    base = {"project": "rx2", "component": "rx2", "expected_revision": 2, "by": "Shah",
            "decisions": [{"proposal": j1.id, "action": "approve"}]}
    stale = client.call("decide_datasheet_values", base | {"review_sequence": 1})
    assert stale.diagnostics[0].code == "DATASHEET_REVIEW_STALE"
    moved = client.call("decide_datasheet_values", base | {
        "review_sequence": state.sequence, "expected_revision": 1})
    assert moved.diagnostics[0].code == "PROJECT_REVISION_CONFLICT"
    unknown = client.call("decide_datasheet_values", base | {
        "review_sequence": state.sequence, "component": "nope"})
    assert unknown.diagnostics[0].code == "DATASHEET_UNKNOWN_ENTITY"
    rejected = client.call("decide_datasheet_values", base | {
        "review_sequence": state.sequence,
        "decisions": [{"proposal": j1.id, "action": "reject"}]})
    assert rejected.status == "ok" and rejected.result.revision == 2  # no value, no revision
    assert rejected.result.changed == []


def test_the_designer_decision_file_is_applied_with_its_checks(client):
    imported(client)
    state = review(client)
    j1 = one(state, J1, extractor="example-agent")
    table_j1 = one(state, J1, extractor="rdsa.datasheet.table")
    data = {"schema": dt.DECISION_SCHEMA, "version": "1.0", "project_id": "rx2",
            "component": "rx2", "expected_revision": 2, "review_sequence": state.sequence,
            "by": "Shah", "created_by": "RDSA Robot Designer",
            "decisions": [{"proposal": j1.id, "action": "approve", "supersedes": [table_j1.id]}]}
    (client.inputs / "decisions.json").write_text(json.dumps(data))
    applied = client.call("apply_datasheet_decisions", {"project": "rx2",
                                                        "file": "decisions.json"})
    assert applied.status == "ok", applied.diagnostics
    assert applied.result.revision == 3 and applied.result.changed == [J1]
    for bad, code in (({"schema": "x"}, "DATASHEET_DECISION_INVALID"),
                      ({"version": "2.0"}, "DATASHEET_UNSUPPORTED_VERSION"),
                      ({"colour": "red"}, "DATASHEET_DECISION_INVALID"),
                      ({"project_id": "other"}, "DATASHEET_DECISION_INVALID"),
                      ({"decisions": []}, "DATASHEET_DECISION_INVALID")):
        (client.inputs / "bad.json").write_text(json.dumps(data | bad))
        answer = client.call("apply_datasheet_decisions", {"project": "rx2", "file": "bad.json"})
        assert answer.diagnostics[0].code == code, (bad, answer.diagnostics)
    (client.inputs / "bad.json").write_text("not json")
    answer = client.call("apply_datasheet_decisions", {"project": "rx2", "file": "bad.json"})
    assert answer.diagnostics[0].code == "DATASHEET_DECISION_INVALID"


def test_imports_refuse_bad_files_and_unknown_projects(client):
    (client.inputs / "unsafe.yaml").write_text("x: !!python/object/apply:os.system ['echo']\n")
    answer = client.call("import_datasheet", {"project": "rx2", "file": "unsafe.yaml"})
    assert answer.diagnostics[0].code == "DATASHEET_YAML_UNSAFE"
    answer = client.call("import_datasheet", {"project": "nope", "file": "agent-proposal.yaml"})
    assert answer.status != "ok"
    answer = client.call("import_datasheet", {"project": "rx2", "file": "agent-proposal.yaml",
                                              "document": "joint-table.csv"})
    assert answer.diagnostics[0].code == "DATASHEET_DOCUMENT_DIGEST_MISMATCH"
    (client.inputs / "folder").mkdir()
    answer = client.call("import_datasheet", {"project": "rx2", "file": "folder"})
    assert answer.diagnostics[0].code == "DATASHEET_FILE_INVALID"
    answer = client.call("import_engineering_table", {
        "project": "rx2", "file": "joint-table.csv", "mapping": {"value_column": "nope",
                                                                 "component": "rx2",
                                                                 "property": "specs.reach"},
        "id": "t", "name": "t"})
    assert answer.diagnostics[0].code == "DATASHEET_COLUMN_MISSING"
    assert review(client).sequence == 0


def test_quotes_and_printed_values_leave_only_as_file_text(client):
    imported(client)
    result = review(client).model_dump(mode="json")
    quoted = next(p for p in result["proposals"] if p["quote"])
    out = DisclosurePolicy().disclose(result)
    sent = next(p for p in out["proposals"] if p["id"] == quoted["id"])
    assert sent["quote"] != quoted["quote"] and sent["original"] != quoted["original"]
    assert sent["value"] == quoted["value"] and sent["unit"] == quoted["unit"]
    released = DisclosurePolicy(levels={**DisclosurePolicy().levels, "source_text": "release"})
    assert next(p for p in released.disclose(result)["proposals"]
                if p["id"] == quoted["id"])["quote"] == quoted["quote"]


def test_values_reach_the_model_only_through_an_approval(client):
    imported(client)
    opened = client.call("open_draft", {"project": "rx2"})
    assert opened.result.revision == 2  # imports wrote evidence, no revision
    state = review(client)
    assert all(p.status == "pending" for p in state.proposals)
    speed = one(state, J1, extractor="example-agent")
    assert speed.value == pytest.approx(math.radians(150)) and speed.original["unit"] == "deg/s"
