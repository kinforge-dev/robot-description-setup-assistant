"""Engineering tables and datasheet review (#306). Each test names the criterion it covers.

Fixtures in schemas/examples/datasheet are invented: a two-axis arm, a joint table, a two-page
datasheet with one intentional discrepancy (the payload's TCP offset is 100 mm on page 1 and
150 mm on page 2) and the proposal an agent submits for it. RDSA_WRITE_CASES=1 rewrites the
example outputs (normalized proposal, decision, trace).
"""
from __future__ import annotations

import json
import math
import os
import socket
from pathlib import Path

import pytest
import yaml
from rdsa.contracts import definition as rd
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.datasheet import importers as im
from rdsa.datasheet import review as rv
from rdsa.project import ProjectError, ProjectStore, export_archive, import_archive
from rdsa.workspace import Workspace

from rdsa import datasheet as ds

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "schemas/examples/datasheet"
MAPPING = {"component_column": "component", "property_column": "property",
           "value_column": "value", "unit_column": "unit", "qualifier_column": "qualifier",
           "text_column": "printed"}
AT = "2026-12-30T12:00:00Z"


def arm() -> rd.RobotDefinition:
    definition, found = rd.load_file(EXAMPLES / "rx2_arm.yaml")
    assert definition is not None, found
    return definition


def table_review(review: rv.Review | None = None):
    return im.table(review or rv.Review(), (EXAMPLES / "joint-table.csv").read_bytes(), MAPPING,
                    id="rx2_table", name="RX2 joint table (invented)")


def datasheet_review(review: rv.Review | None = None):
    return im.propose_text(review or rv.Review(),
                           (EXAMPLES / "agent-proposal.yaml").read_text(encoding="utf-8"),
                           "yaml", document_bytes=(EXAMPLES / "datasheet.txt").read_bytes())


def by(proposals, prop: str, **match):
    found = [p for p in proposals if p.property == prop and all(
        getattr(p, k) == v for k, v in match.items())]
    assert len(found) == 1, (prop, found)
    return found[0]


def codes(diagnostics) -> list[str]:
    return [d.code for d in diagnostics]


def measured(review: rv.Review, prop: str, value: float, unit: str, **extra):
    """A value the engineer measured, entered as a person with a measurement log."""
    log = b"bench log 2026-12-29: J1 no-load speed 2.5 rad/s; payload test 4.6 kg\n"
    payload = {"schema": "rdsa.datasheet-proposal", "version": "1.0",
               "document": {"id": "rx2_bench_log", "kind": "measurement",
                            "name": "Bench log", "media_type": "text/plain"},
               "extractor": {"kind": "person", "name": "Shah"},
               "proposals": [{"component": "rx2", "property": prop, "value": value,
                              "unit": unit, "qualifier": "measured",
                              "locator": {"page": 1, "quote": extra.pop("quote")}, **extra}]}
    review, added, found = im.propose(review, payload, document_bytes=log)
    assert not [d for d in found if d.severity == "error"], found
    return review, added[0], found


# Criterion 1: 150 deg/s is about 2.617994 rad/s, with its original unit and a locator ----------


def test_degrees_per_second_normalize_with_original_and_locator():
    review, added, found = table_review()
    j1 = by(added, "joints.j1.limit.velocity")
    assert j1.value == pytest.approx(2.617994, abs=1e-6)
    assert j1.value == math.radians(150)
    assert j1.unit == "rad/s"
    assert (j1.original.value, j1.original.unit, j1.original.text) == (150.0, "deg/s",
                                                                       "150 °/s")
    assert (j1.locator.document, j1.locator.cell, j1.locator.row) == ("rx2_table", "C2", 2)
    assert j1.locator.sha256 == im.sha256((EXAMPLES / "joint-table.csv").read_bytes())
    review = rv.decide(review, j1.id, "approve", by="Shah", at=AT)
    traced = rv.trace(review, j1.id)
    assert traced["proposal"]["locator"]["cell"] == "C2"
    assert traced["status"] == "approved"
    applied = rv.apply(arm(), review)
    assert applied.definition.joint("j1").limit.velocity == math.radians(150)
    trace = applied.definition.provenance["joints.j1.limit.velocity"]
    assert trace.formula == "150 deg/s as rad/s"
    assert trace.source == "source:rx2_table"
    assert "cell C2" in trace.note and j1.id in trace.note
    assert any(s.id == "rx2_table" and s.sha256 == j1.locator.sha256
               for s in applied.definition.sources)


def test_motor_speed_ratio_and_unknowns_stay_distinct():
    review, added, _ = table_review()
    speed = by(added, "joints.j1.motor.rated_speed")
    ratio = by(added, "joints.j1.transmission.ratio")
    assert speed.value == pytest.approx(3000 * 2 * math.pi / 60) and speed.unit == "rad/s"
    assert ratio.value == 100.0 and ratio.unit == "1"
    for p in (speed, ratio):
        review = rv.decide(review, p.id, "approve", by="Shah")
    applied = rv.apply(arm(), review)
    # Neither a motor speed nor a ratio becomes, or derives, a joint limit.
    assert applied.definition.joint("j1").limit.velocity is None
    assert applied.changed == ()
    specs = {s["property"]: s for s in rv.specifications(review, "rx2")}
    assert set(specs) == {"joints.j1.motor.rated_speed", "joints.j1.transmission.ratio"}
    # The joint effort of j2 had no unit, so it is still unknown and still asked for.
    asked = [q.path for q in rd.readiness(applied.definition, "urdf").questions]
    assert any("joints[1].limit.effort" in str(path) for path in asked), asked


# Criterion 2: typical and measured stay apart; contradictory conditions go to review ------------


def test_contradictory_payload_conditions_trigger_review():
    review, added, found = datasheet_review()
    disagree = [d for d in found if d.code == "DATASHEET_CONDITIONS_DISAGREE"]
    assert len(disagree) == 1
    sides = disagree[0].observed
    assert {s["conditions"]["tcp_offset"] for s in sides} == {"100 mm", "150 mm"}
    assert {s["where"] for s in sides} == {"page 1", "page 2"}
    near = by(added, "specs.payload", conditions={"tcp_offset": rv.Condition(
        value=0.1, unit="m", original="100 mm")})
    far = next(p for p in added if p.property == "specs.payload" and p.id != near.id)
    with pytest.raises(rv.DatasheetError) as refused:
        rv.decide(review, near.id, "approve", by="Shah")
    assert refused.value.code == "DATASHEET_REVIEW_CONFLICT"
    assert refused.value.diagnostics[0].expected == {"supersedes": [far.id]}
    assert rv.specifications(review, "rx2") == []  # nothing approved by arrival order
    review = rv.decide(review, far.id, "approve", by="Shah", supersedes=[near.id],
                       note="Page 2 load diagram governs; page 1 is a summary.", at=AT)
    statuses = {e.proposal.id: e.status for e in rv.entries(review)}
    assert statuses[far.id] == "approved" and statuses[near.id] == "superseded"
    assert [s["conditions"]["tcp_offset"]["value"] for s in
            rv.specifications(review, "rx2")] == [0.15]
    _write("decision.json", rv.trace(review, far.id)["decisions"][0])


def test_typical_and_measured_values_remain_distinguishable():
    review, added, _ = datasheet_review()
    typical = by(added, "specs.payload", conditions={"tcp_offset": rv.Condition(
        value=0.15, unit="m", original="150 mm")})
    review, weighed, found = measured(review, "specs.payload", 4.6, "kg",
                                      conditions={"tcp_offset": {"value": 150, "unit": "mm"}},
                                      quote="payload test 4.6 kg")
    other = next(p.id for p in added if p.property == "specs.payload" and p.id != typical.id)
    review = rv.decide(review, typical.id, "approve", by="Shah", supersedes=[other])
    review = rv.decide(review, weighed.id, "approve", by="Shah")  # another slot: no conflict
    specs = {s["qualifier"]: s for s in rv.specifications(review, "rx2")
             if s["property"] == "specs.payload"}
    assert set(specs) == {"typical", "measured"}
    assert specs["typical"]["value"] == 5.0 and specs["measured"]["value"] == 4.6
    assert specs["measured"]["trace"]["document"]["kind"] == "measurement"

    # For one definition field, a measured and a datasheet value compete and stay labelled.
    datasheet_j1 = by(added, "joints.j1.limit.velocity")
    review, bench, found = measured(review, "joints.j1.limit.velocity", 2.5, "rad/s",
                                    quote="J1 no-load speed 2.5 rad/s")
    assert "DATASHEET_VALUES_DISAGREE" in codes(found)
    review = rv.decide(review, datasheet_j1.id, "approve", by="Shah",
                       supersedes=[bench.id])
    trace = rv.apply(arm(), review).definition.provenance["joints.j1.limit.velocity"]
    assert (trace.provenance, trace.confidence) == ("sourced", "datasheet")
    assert "maximum" in trace.note
    review = rv.decide(review, bench.id, "approve", by="Shah", supersedes=[datasheet_j1.id])
    applied = rv.apply(arm(), review)
    assert applied.definition.joint("j1").limit.velocity == 2.5
    trace = applied.definition.provenance["joints.j1.limit.velocity"]
    assert (trace.provenance, trace.confidence) == ("user", "measured")
    history = rv.trace(review, datasheet_j1.id)
    assert history["status"] == "superseded"
    assert [d["action"] for d in history["decisions"]] == ["approve", "approve"]


def test_a_later_proposal_never_replaces_an_approved_value():
    review, added, _ = table_review()
    j1 = by(added, "joints.j1.limit.velocity")
    review = rv.decide(review, j1.id, "approve", by="Shah")
    review, bench, _ = measured(review, "joints.j1.limit.velocity", 2.5, "rad/s",
                                quote="J1 no-load speed 2.5 rad/s")
    assert rv.apply(arm(), review).definition.joint("j1").limit.velocity == math.radians(150)
    with pytest.raises(rv.DatasheetError) as refused:
        rv.decide(review, bench.id, "approve", by="Shah")
    assert refused.value.code == "DATASHEET_REVIEW_CONFLICT"
    # Equal values from two documents do not conflict, but the slot is taken once approved.
    review2, more, _ = datasheet_review(review)
    sheet = by(more, "joints.j1.limit.velocity")
    assert sheet.id not in next(e for e in rv.entries(review2)
                                if e.proposal.id == j1.id).conflicts
    with pytest.raises(rv.DatasheetError):
        rv.decide(review2, sheet.id, "approve", by="Shah")
    with pytest.raises(rv.DatasheetError) as pending:  # the bench value still disagrees
        rv.decide(review2, sheet.id, "approve", by="Shah", supersedes=[j1.id])
    assert pending.value.diagnostics[0].expected == {"supersedes": [bench.id]}
    review2 = rv.decide(review2, sheet.id, "approve", by="Shah", supersedes=[j1.id, bench.id])
    trace = rv.apply(arm(), review2).definition.provenance["joints.j1.limit.velocity"]
    assert trace.source == "source:rx2_datasheet" and "page 2" in trace.note


# Criterion 3: a changed document needs reconfirmation; rejections change nothing ---------------


def test_changed_document_digest_requires_reconfirmation():
    review, added, _ = datasheet_review()
    j1 = by(added, "joints.j1.limit.velocity")
    review = rv.decide(review, j1.id, "approve", by="Shah")
    with_value = rv.apply(arm(), review).definition
    assert with_value.joint("j1").limit.velocity == math.radians(150)
    revised = (EXAMPLES / "datasheet.txt").read_bytes().replace(b"Page 2 of 2",
                                                                b"Page 2 of 2 (rev B)")
    new = im.document(revised, "rx2_datasheet", "datasheet",
                      "Example RX2 datasheet (invented)", media_type="text/plain")
    review, found = rv.register(review, new)
    assert codes(found) == ["DATASHEET_DOCUMENT_CHANGED"]
    assert j1.id in found[0].evidence
    assert {e.proposal.id: e.status for e in rv.entries(review)}[j1.id] == \
        "needs_reconfirmation"
    applied = rv.apply(with_value, review)
    assert applied.definition.joint("j1").limit.velocity is None
    assert applied.cleared == ("joints.j1.limit.velocity",)
    assert "DATASHEET_APPROVAL_WITHDRAWN" in codes(applied.diagnostics)
    # A stale approval cannot be renewed by approving again, only by reconfirming with a page.
    with pytest.raises(rv.DatasheetError) as stale:
        rv.decide(review, j1.id, "approve", by="Shah")
    assert stale.value.code == "DATASHEET_APPROVAL_STALE"
    with pytest.raises(rv.DatasheetError) as no_page:
        rv.decide(review, j1.id, "reconfirm", by="Shah")
    assert no_page.value.code == "DATASHEET_LOCATOR_MISSING"
    review = rv.decide(review, j1.id, "reconfirm", by="Shah", page=2,
                       note="Unchanged in rev B.")
    entry = next(e for e in rv.entries(review) if e.proposal.id == j1.id)
    assert entry.status == "approved" and entry.decision.locator.sha256 == new.sha256
    with pytest.raises(rv.DatasheetError) as again:
        rv.decide(review, j1.id, "reconfirm", by="Shah", page=2)
    assert again.value.code == "DATASHEET_NOTHING_TO_RECONFIRM"
    applied = rv.apply(arm(), review)
    assert applied.definition.joint("j1").limit.velocity == math.radians(150)
    assert next(s for s in applied.definition.sources if s.id == "rx2_datasheet").sha256 \
        == new.sha256


def test_rejected_proposals_never_change_the_model():
    review, added, _ = datasheet_review()
    before = arm()
    for proposal in added:
        review = rv.decide(review, proposal.id, "reject", by="Shah", note="not checked yet")
    applied = rv.apply(before, review)
    assert rd.identity(applied.definition) == rd.identity(before)
    assert applied.changed == applied.cleared == ()
    # Approve, apply, then reject: the value leaves the model again and is unknown.
    j1 = by(added, "joints.j1.limit.velocity")
    review = rv.decide(review, j1.id, "approve", by="Shah")
    with_value = rv.apply(before, review).definition
    assert with_value.joint("j1").limit.velocity is not None
    review = rv.decide(review, j1.id, "reject", by="Shah", note="wrong axis")
    applied = rv.apply(with_value, review)
    assert applied.definition.joint("j1").limit.velocity is None
    assert "joints.j1.limit.velocity" not in applied.definition.provenance
    assert rd.identity(applied.definition) == rd.identity(before)


# Criterion 4: an agent submits a proposal without sending the document anywhere -----------------


def test_agent_proposal_needs_no_document_body_and_no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("no network during a proposal")
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    payload = yaml.safe_load((EXAMPLES / "agent-proposal.yaml").read_text(encoding="utf-8"))
    review, added, found = im.propose(rv.Review(), payload)  # digest only, no bytes
    assert len(added) == 5 and not [d for d in found if d.severity == "error"]
    assert {p.checks.get("locator") for p in added if p.locator.page} == {"not_run"}
    stored = json.dumps(review.dump())
    text = (EXAMPLES / "datasheet.txt").read_text(encoding="utf-8")
    assert "Repeatability" in text and "Repeatability" not in stored  # only quotes are kept
    assert all(len(p.locator.quote or "") <= rv.QUOTE_LIMIT for p in added)
    # The same submission again adds nothing: retries are safe.
    again, repeated, notes = im.propose(review, payload)
    assert again.sequence == review.sequence and codes(notes).count(
        "DATASHEET_PROPOSAL_EXISTS") == 5
    _write("normalized-proposal.json", by(added, "joints.j1.limit.velocity").model_dump(
        mode="json", exclude_none=True))


def test_digest_given_with_the_file_must_match_it():
    payload = yaml.safe_load((EXAMPLES / "agent-proposal.yaml").read_text(encoding="utf-8"))
    _, added, found = im.propose(rv.Review(), payload, document_bytes=b"other bytes")
    assert added == [] and codes(found) == ["DATASHEET_DOCUMENT_DIGEST_MISMATCH"]
    payload["document"].pop("sha256")
    _, added, found = im.propose(rv.Review(), payload)
    assert codes(found) == ["DATASHEET_DOCUMENT_DIGEST_MISSING"]


# Verification and handoff: wrong page, missing unit, duplicate row, unsafe input ----------------


def test_wrong_page_is_found_and_blocks_approval():
    review, added, found = datasheet_review()
    wrong = [d for d in found if d.code == "DATASHEET_LOCATOR_QUOTE_NOT_FOUND"]
    assert len(wrong) == 1 and wrong[0].expected == [2]
    assert wrong[0].path == "proposals[3].locator.page"
    j2 = by(added, "joints.j2.limit.velocity")
    assert j2.checks == {"locator": "fail"}
    with pytest.raises(rv.DatasheetError) as refused:
        rv.decide(review, j2.id, "approve", by="Shah")
    assert refused.value.code == "DATASHEET_LOCATOR_FAILED"
    assert all(p.checks["locator"] == "pass" for p in added if p.id != j2.id)


def test_table_rejects_missing_unit_duplicate_row_and_formula():
    review, added, found = table_review()
    assert len(added) == 5
    problems = {d.code: d for d in found}
    assert problems["DATASHEET_DUPLICATE_ROW"].path == "row 7"
    assert problems["DATASHEET_DUPLICATE_ROW"].observed == 2
    assert problems["DATASHEET_UNIT_MISSING"].path.startswith("row 8")
    assert problems["DATASHEET_FORMULA_REJECTED"].entity == "C9"
    assert not any(p.locator.row in (7, 8, 9) for p in added)


@pytest.mark.parametrize(("text", "code"), [
    ("value\n=SUM(A1:A3)\n", "DATASHEET_FORMULA_REJECTED"),
    ("value\n@cmd\n", "DATASHEET_FORMULA_REJECTED"),
    ("value\n+cmd|' /C calc'!A0\n", "DATASHEET_FORMULA_REJECTED"),
    ("value\nnan\n", "DATASHEET_VALUE_NOT_FINITE"),
    ("value\ninf\n", "DATASHEET_VALUE_NOT_FINITE"),
    ("value\nfast\n", "DATASHEET_VALUE_NOT_NUMBER"),
    ("value,unit\n,deg/s\n", "DATASHEET_VALUE_MISSING"),
])
def test_unsafe_or_unreadable_cells(text, code):
    mapping = {"component": "rx2", "property": "joints.j1.limit.velocity",
               "value_column": "value", "unit": "deg/s"}
    _, added, found = im.table(rv.Review(), text.encode(), mapping, id="t", name="t")
    assert added == [] and code in codes(found)


def test_negative_numbers_are_values_not_formulas():
    mapping = {"component": "rx2", "property": "joints.j1.limit.lower",
               "value_column": "value", "unit": "deg"}
    _, added, found = im.table(rv.Review(), b"value\n-170\n", mapping, id="t", name="t")
    assert added[0].value == math.radians(-170)


@pytest.mark.parametrize(("item", "code"), [
    ({"value": 150, "unit": "mm"}, "DATASHEET_UNIT_MISMATCH"),
    ({"value": 150, "unit": "furlong/s"}, "DATASHEET_UNKNOWN_UNIT"),
    ({"value": 150}, "DATASHEET_UNIT_MISSING"),
    ({"value": "150", "unit": "deg/s"}, "DATASHEET_VALUE_NOT_NUMBER"),
    ({"value": True, "unit": "deg/s"}, "DATASHEET_VALUE_NOT_NUMBER"),
    ({"value": 150, "unit": "deg/s", "property": "joints.j1.gearbox"},
     "DATASHEET_PROPERTY_UNKNOWN"),
    ({"value": 150, "unit": "deg/s", "locator": None}, "DATASHEET_LOCATOR_MISSING"),
    ({"value": 150, "unit": "deg/s", "locator": {"page": 3}},
     "DATASHEET_LOCATOR_PAGE_OUT_OF_RANGE"),
    ({"value": 150, "unit": "deg/s", "locator": {"page": 1, "sha256": "0" * 64}},
     "DATASHEET_DOCUMENT_DIGEST_MISMATCH"),
    ({"value": 150, "unit": "deg/s", "locator": {"page": 1, "document": "other"}},
     "DATASHEET_LOCATOR_DOCUMENT"),
    ({"value": 150, "unit": "deg/s", "locator": {"page": 1, "quote": "x" * 501}},
     "DATASHEET_INVALID"),
    ({"value": 150, "unit": "deg/s", "colour": "red"}, "DATASHEET_INVALID"),
    ({"value": 150, "unit": "deg/s", "component": "RX 2"}, "DATASHEET_INVALID"),
    ({"value": 150, "unit": "deg/s", "conditions": {"tcp_offset": {"value": 1}}},
     "DATASHEET_INVALID"),
    ({"value": 150, "unit": "deg/s", "conditions": {"Bad Name": "x"}}, "DATASHEET_INVALID"),
    ({"value": 150, "unit": "deg/s", "conditions": {"tcp_offset": {"value": 1, "unit": "zz"}}},
     "DATASHEET_UNKNOWN_UNIT"),
    ({"value": 150, "unit": "deg/s", "conditions": []}, "DATASHEET_INVALID"),
    ({"property": "joints.j1.transmission.ratio", "value": 0, "unit": None},
     "DATASHEET_VALUE_NOT_FINITE"),
    ({"property": "joints.j1.transmission.ratio", "value": 100, "unit": "rpm"},
     "DATASHEET_UNIT_MISMATCH"),
    ({"property": "joints.j1.datasheet_axis", "value": "", "unit": None}, "DATASHEET_INVALID"),
    ({"property": "joints.j1.datasheet_axis", "value": "A1", "unit": "deg"},
     "DATASHEET_UNIT_MISMATCH"),
])
def test_normalize_refuses_with_a_code(item, code):
    doc = rv.Document(id="d", kind="datasheet", name="d", sha256="a" * 64, pages=2)
    raw = {"component": "rx2", "property": "joints.j1.limit.velocity",
           "locator": {"page": 1}} | item
    if raw.get("locator") is None:
        raw.pop("locator")
    proposal, found = rv.normalize(raw, doc, rv.Extractor(kind="agent", name="a"))
    assert proposal is None and code in codes(found), found


def test_nonfinite_values_are_refused_in_json_and_yaml():
    for text, fmt in (('{"value": NaN}', "json"), ("value: .nan\n", "yaml")):
        data, found = im.parse(text, fmt)
        if fmt == "json":
            assert codes(found) == ["DATASHEET_PARSE_ERROR"]
            continue
        raw = {"component": "rx2", "property": "specs.reach", "value": data["value"],
               "unit": "m", "locator": {"page": 1}}
        doc = rv.Document(id="d", kind="datasheet", name="d", sha256="a" * 64)
        _, found = rv.normalize(raw, doc, rv.Extractor(kind="agent", name="a"))
        assert codes(found) == ["DATASHEET_VALUE_NOT_FINITE"]


def test_unsafe_yaml_is_refused_before_anything_is_built():
    text = "schema: rdsa.datasheet-proposal\nx: !!python/object/apply:os.system ['echo hi']\n"
    review, added, found = im.propose_text(rv.Review(), text, "yaml")
    assert codes(found) == ["DATASHEET_YAML_UNSAFE"] and review.sequence == 0
    _, _, found = im.propose_text(rv.Review(), "a: 1\na: 2\n", "yaml")
    assert codes(found) == ["DATASHEET_PARSE_ERROR"]


def test_curves_conditions_and_text_properties():
    doc = rv.Document(id="d", kind="datasheet", name="d", sha256="a" * 64)
    extractor = rv.Extractor(kind="agent", name="a")
    curve, found = rv.normalize({"component": "rx2", "property": "specs.payload_curve",
                                 "value": {"x": [100, 150, 200], "y": [5, 5, 3.5]},
                                 "x_unit": "mm", "y_unit": "kg",
                                 "conditions": {"orientation": "wrist down"},
                                 "locator": {"page": 2}}, doc, extractor)
    assert curve is not None and curve.value.x == (0.1, 0.15, 0.2) and curve.value.y_unit == "kg"
    assert curve.original.value["x_unit"] == "mm" and found == []
    for value in ({"x": [2, 1], "y": [1, 1]}, {"x": [1], "y": [1]}, [1, 2]):
        bad, found = rv.normalize({"component": "rx2", "property": "specs.payload_curve",
                                   "value": value, "x_unit": "mm", "y_unit": "kg",
                                   "locator": {"page": 2}}, doc, extractor)
        assert bad is None and codes(found) == ["DATASHEET_INVALID"]
    bad, found = rv.normalize({"component": "rx2", "property": "specs.payload_curve",
                               "value": {"x": [1, 2], "y": [1, 2]}, "x_unit": "kg",
                               "y_unit": "kg", "locator": {"page": 2}}, doc, extractor)
    assert codes(found) == ["DATASHEET_UNIT_MISMATCH"]
    axis, found = rv.normalize({"component": "rx2", "property": "joints.j1.datasheet_axis",
                                "value": " A1, positive counterclockwise seen from above ",
                                "locator": {"page": 2}}, doc, extractor)
    assert axis.value == "A1, positive counterclockwise seen from above" and axis.unit is None
    payload, found = rv.normalize({"component": "rx2", "property": "specs.payload", "value": 5,
                                   "unit": "kg", "locator": {"page": 1}}, doc, extractor)
    assert codes(found) == ["DATASHEET_CONDITIONS_MISSING"] and payload is not None


# Applying, ids and the review's own checks ---------------------------------------------------


def test_apply_checks_joint_type_and_entities():
    doc = rv.Document(id="d", kind="datasheet", name="Sheet", sha256="b" * 64, pages=1)
    review, _ = rv.register(rv.Review(), doc)
    items = [{"component": "rx2", "property": "joints.j1.limit.velocity", "value": 0.5,
              "unit": "m/s", "locator": {"page": 1}},
             {"component": "rx2", "property": "joints.j9.limit.effort", "value": 3,
              "unit": "N m", "locator": {"page": 1}},
             {"component": "rx2", "property": "links.link9.inertial.mass_kg", "value": 3,
              "unit": "kg", "locator": {"page": 1}},
             {"component": "rx2", "property": "links.link2.inertial.mass_kg", "value": 1500,
              "unit": "g", "locator": {"page": 1}},
             {"component": "other", "property": "links.link2.inertial.mass_kg", "value": 1,
              "unit": "kg", "locator": {"page": 1}}]
    review, added, _ = rv.submit(review, "d", rv.Extractor(kind="person", name="Shah"), items)
    for proposal in added:
        review = rv.decide(review, proposal.id, "approve", by="Shah")
    applied = rv.apply(arm(), review)
    assert codes(applied.diagnostics).count("DATASHEET_UNKNOWN_ENTITY") == 2
    assert "DATASHEET_DIMENSION_MISMATCH" in codes(applied.diagnostics)
    assert applied.changed == ("links.link2.inertial.mass_kg",)
    assert applied.definition.link("link2").inertial.mass_kg == 1.5
    trace = applied.definition.provenance["links.link2.inertial.mass_kg"]
    assert (trace.provenance, trace.confidence) == ("user", "datasheet")


def test_apply_refuses_values_the_definition_refuses():
    doc = rv.Document(id="d", kind="table", name="T", sha256="c" * 64)
    review, _ = rv.register(rv.Review(), doc)
    review, added, _ = rv.submit(review, "d", rv.Extractor(kind="table", name="t"), [
        {"component": "rx2", "property": "joints.j2.limit.lower", "value": 3, "unit": "rad",
         "locator": {"row": 2}}])
    review = rv.decide(review, added[0].id, "approve", by="Shah")
    with pytest.raises(DiagnosticError):
        rv.apply(arm(), review)  # lower 3 rad is above the upper 2 rad


def test_decisions_check_the_review_sequence_and_their_arguments():
    review, added, _ = datasheet_review()
    j1 = by(added, "joints.j1.limit.velocity")
    with pytest.raises(rv.DatasheetError) as stale:
        rv.decide(review, j1.id, "approve", by="Shah", base=review.sequence - 1)
    assert stale.value.code == "DATASHEET_REVIEW_STALE"
    assert rv.decide(review, j1.id, "approve", by="Shah", base=review.sequence).sequence == \
        review.sequence + 1
    for kwargs, code in (({"proposal_id": "p_nope"}, "DATASHEET_PROPOSAL_UNKNOWN"),
                         ({"supersedes": ["p_nope"]}, "DATASHEET_PROPOSAL_UNKNOWN"),
                         ({"supersedes": [j1.id]}, "DATASHEET_PROPOSAL_UNKNOWN")):
        args = {"proposal_id": j1.id, "action": "approve", "by": "Shah"} | kwargs
        with pytest.raises(rv.DatasheetError) as refused:
            rv.decide(review, **args)
        assert refused.value.code == code
    with pytest.raises(rv.DatasheetError) as refused:
        rv.decide(review, j1.id, "reject", by="Shah", supersedes=[added[0].id])
    assert refused.value.code == "DATASHEET_INVALID"
    with pytest.raises(rv.DatasheetError):
        rv.submit(review, "unregistered", rv.Extractor(kind="agent", name="a"), [])


def test_review_round_trips_and_refuses_other_versions():
    review, _, _ = datasheet_review()
    again = rv.load(json.loads(json.dumps(review.dump())))
    assert again == review
    with pytest.raises(rv.DatasheetError) as other:
        rv.load({"schema": rv.SCHEMA, "version": "2.0", "events": []})
    assert other.value.code == "DATASHEET_UNSUPPORTED_VERSION"
    for bad in ({"version": "1.0", "events": {}}, [{"type": "nonsense"}]):
        with pytest.raises(rv.DatasheetError):
            rv.load(bad)
    payload = yaml.safe_load((EXAMPLES / "agent-proposal.yaml").read_text(encoding="utf-8"))
    _, _, found = im.propose(rv.Review(), payload | {"version": "2.0"})
    assert codes(found) == ["DATASHEET_UNSUPPORTED_VERSION"]
    _, _, found = im.propose(rv.Review(), {"schema": "rdsa.datasheet-proposal"})
    assert codes(found) == ["DATASHEET_INVALID"]
    # Registering the same document again records nothing.
    doc = review.documents()["rx2_datasheet"]
    assert rv.register(review, doc) == (review, [])


@pytest.mark.parametrize(("mapping", "code"), [
    ({"value_column": "nope", "component": "rx2", "property": "specs.reach"},
     "DATASHEET_COLUMN_MISSING"),
    ({"value_column": "value", "property": "specs.reach"}, "DATASHEET_INVALID"),
    ({"value_column": "value", "component": "rx2", "property": "specs.reach",
      "delimiter": ";;"}, "DATASHEET_INVALID"),
])
def test_table_mapping_errors(mapping, code):
    _, added, found = im.table(rv.Review(), b"value\n1\n", mapping, id="t", name="t")
    assert added == [] and codes(found) == [code]


def test_table_conditions_sheet_and_limits():
    text = (b"payload,offset,offset_unit,orientation\n5,100,mm,wrist down\n4,,mm,\n"
            b"3,200,mm,flange up\n")
    mapping = {"component": "rx2", "property": "specs.payload", "value_column": "payload",
               "unit": "kg", "qualifier": "rated", "sheet": "Loads",
               "conditions": {"tcp_offset": {"column": "offset", "unit_column": "offset_unit"},
                              "orientation": {"column": "orientation"}}}
    _, added, found = im.table(rv.Review(), text, mapping, id="loads", name="Loads",
                               kind="spreadsheet")
    first = added[0]
    assert first.conditions["tcp_offset"].value == 0.1
    assert first.conditions["orientation"].value == "wrist down"
    assert first.locator.sheet == "Loads" and first.locator.cell == "A2"
    assert added[1].conditions == {} and "DATASHEET_CONDITIONS_MISSING" in codes(found)
    for data, code in ((b"", "DATASHEET_PARSE_ERROR"), (b"\xff\xfe", "DATASHEET_PARSE_ERROR"),
                       (b"payload\n\n", "DATASHEET_NOTHING_TO_ADD")):
        _, _, found = im.table(rv.Review(), data, mapping | {"conditions": {}}, id="t",
                               name="t")
        assert code in codes(found)
    assert im._letters(0) == "A" and im._letters(27) == "AB"


def test_pdf_pages_are_read_locally_when_pypdf_is_installed():
    pytest.importorskip("pypdf")
    pdf = _pdf(["Rated payload: 5 kg at 100 mm TCP offset", "J1 max speed: 150 deg/s"])
    doc = im.document(pdf, "pdf_sheet", "datasheet", "PDF sheet", filename="sheet.pdf")
    assert doc.pages == 2 and doc.media_type == "application/pdf"
    pages = im.pages_of(pdf, doc.media_type)
    assert im.check_locator("J1 max speed: 150 deg/s", 2, pages)[0] == "pass"
    status, found = im.check_locator("J1 max speed: 150 deg/s", 1, pages)
    assert status == "fail" and found.expected == [2]
    assert im.pages_of(b"%PDF-1.4 broken", "application/pdf") is None


def test_locator_checks_without_readable_pages():
    assert im.check_locator("q", 1, None) == ("not_run", None)
    assert im.check_locator(None, 1, ["x"]) == ("unknown", None)
    status, found = im.check_locator("nowhere", 1, ["a", "b"])
    assert status == "fail" and found.expected is None
    assert im.pages_of(b"x", "application/octet-stream") is None


# Persistence in a project (#294) -------------------------------------------------------------


@pytest.fixture
def project(tmp_path: Path):
    (tmp_path / "in").mkdir()
    (tmp_path / "out").mkdir()
    store = ProjectStore(Workspace(tmp_path / "in", tmp_path / "out"))
    store.create("rx2", "rx2", "RX2", components=[arm()])
    return store


def test_project_keeps_the_review_as_evidence_and_applies_as_a_revision(project, tmp_path):
    reviewed = ds.ProjectReview(project, "rx2")
    review, (_, added, _) = reviewed.change(datasheet_review)
    j1 = by(added, "joints.j1.limit.velocity")
    reviewed.change(lambda r: rv.decide(r, j1.id, "approve", by="Shah", at=AT))
    assert reviewed.load().sequence == review.sequence + 1
    saved, applied = reviewed.apply("rx2", base=1)
    assert saved.revision.number == 2
    head = project.open("rx2").head.components["rx2"]
    assert head.joint("j1").limit.velocity == math.radians(150)
    assert head.provenance["joints.j1.limit.velocity"].source == "source:rx2_datasheet"
    with pytest.raises(ProjectError) as stale:
        reviewed.apply("rx2", base=1)
    assert stale.value.code == "PROJECT_REVISION_CONFLICT"
    with pytest.raises(rv.DatasheetError):
        reviewed.apply("nope", base=2)
    # The review travels in the archive.
    export_archive(project, "rx2", "rx2.zip")
    (tmp_path / "in/rx2.zip").write_bytes((tmp_path / "out/rx2.zip").read_bytes())
    import_archive(project, "rx2.zip", "copy")
    assert ds.ProjectReview(project, "copy").load() == reviewed.load()
    field = "joints.j1.limit.velocity"
    _write("trace.json", {"review": rv.trace(reviewed.load(), j1.id),
                          "definition": {"component": "rx2", "revision": 2, "field": field,
                                         "value": head.joint("j1").limit.velocity,
                                         "provenance": head.provenance[field].model_dump(
                                             exclude_none=True),
                                         "source": next(s.model_dump(exclude_none=True)
                                                        for s in head.sources
                                                        if s.id == "rx2_datasheet")}})


def test_project_review_refuses_rewrites_and_races(project):
    reviewed = ds.ProjectReview(project, "rx2")
    with pytest.raises(rv.DatasheetError):
        reviewed.change(lambda r: "not a review")

    def racing(review: rv.Review) -> rv.Review:
        project.append_evidence("rx2", {"kind": "rdsa.datasheet-review", "schema": rv.SCHEMA,
                                        "version": "1.0", "type": "document",
                                        "document": {"id": "x", "kind": "other", "name": "x",
                                                     "sha256": "d" * 64}})
        return review
    with pytest.raises(rv.DatasheetError) as raced:
        reviewed.change(racing)
    assert raced.value.code == "DATASHEET_REVIEW_STALE"
    project.append_evidence("rx2", {"kind": "rdsa.other-check", "status": "pass"})
    assert len(ds.project.events(project.evidence("rx2")[0])) == 1


# Example outputs ----------------------------------------------------------------------------


def _write(name: str, data) -> None:
    path = EXAMPLES / name
    text = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text, f"{name} is stale: RDSA_WRITE_CASES=1"


def _pdf(pages: list[str]) -> bytes:
    """A minimal PDF with one line of text per page, written by hand."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None,
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode()}\nendstream")
        content = len(objects)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents "
                       f"{content} 0 R /Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(pages)} >>"
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n" \
        .encode()
    return bytes(out)


def test_example_proposal_matches_the_published_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((REPO / "schemas/datasheet-proposal-1.schema.json").read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    payload = yaml.safe_load((EXAMPLES / "agent-proposal.yaml").read_text(encoding="utf-8"))
    jsonschema.validate(payload, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(payload | {"document_text": "the whole datasheet"}, schema)


def test_browser_cases_of_the_review():
    """The review the Robot Designer replays (frontend/src/__tests__/datasheetReview.test.ts):
    its events, and the statuses, conflicts and open claims the page must find."""
    review, added, _ = datasheet_review()
    review, table, _ = table_review(review)
    review, bench, _ = measured(review, "specs.payload", 4.6, "kg",
                                conditions={"tcp_offset": {"value": 150, "unit": "mm"}},
                                quote="payload test 4.6 kg")
    far = by(added, "specs.payload", conditions={"tcp_offset": rv.Condition(
        value=0.15, unit="m", original="150 mm")})
    near = next(p for p in added if p.property == "specs.payload" and p.id != far.id)
    review = rv.decide(review, far.id, "approve", by="Shah", supersedes=[near.id], at=AT)
    review = rv.decide(review, bench.id, "approve", by="Shah", at=AT)
    effort = by(table, "joints.j1.limit.effort")
    review = rv.decide(review, effort.id, "approve", by="Shah", at=AT)
    reach = by(added, "specs.reach")
    review = rv.decide(review, reach.id, "approve", by="Shah", at=AT)
    review, _ = rv.register(review, im.document(
        b"a table with other contents\n", "rx2_table", "table", "RX2 joint table (invented)",
        media_type="text/csv"))
    cases = {"events": [{"kind": "rdsa.datasheet-review", "sequence": i + 1} | e.dump()
                        for i, e in enumerate(review.events)],
             "entries": [{"id": e.proposal.id, "status": e.status,
                          "conflicts": sorted(e.conflicts)} for e in rv.entries(review)],
             "claims": rv.open_claims(review, "rx2"),
             "must_supersede": {e.proposal.id: sorted(
                 pid for pid, p in review.proposals().items() if pid != e.proposal.id
                 and _blocks(review, e.proposal, pid)) for e in rv.entries(review)}}
    path = REPO / "frontend/src/__tests__/datasheetCases.json"
    text = json.dumps(cases, indent=1, ensure_ascii=False) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text, "datasheetCases.json is stale"
    statuses = {e["status"] for e in cases["entries"]}
    assert {"approved", "superseded", "needs_reconfirmation", "pending"} <= statuses


def _blocks(review: rv.Review, proposal: rv.Proposal, other: str) -> bool:
    """Would approving proposal be refused until supersedes names other?"""
    try:
        rv.decide(review, proposal.id, "approve", by="x", supersedes=[])
    except rv.DatasheetError as error:
        if error.code == "DATASHEET_REVIEW_CONFLICT":
            return other in error.diagnostics[0].expected["supersedes"]
        return False
    return False
