"""Payload rules (#242). The cases are also written to frontend/src/__tests__/payloadCases.json
(RDSA_WRITE_CASES=1), which frontend/src/__tests__/payload.test.ts runs through the browser's
rules, so both say the same."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import overall
from rdsa.rules.payload import Adapter, Question, Terms, check, meaning_of
from rdsa.service import Service
from test_spec import REQUEST

CASES_FILE = Path(__file__).resolve().parents[2] / "frontend/src/__tests__/payloadCases.json"

UR10 = {"arm": "ur10", "arm_rated_payload_kg": 10}
UR10E = {"arm": "ur10e", "arm_rated_payload_kg": 12.5}
F85 = {"gripper": "robotiq_2f85", "gripper_rated_payload_kg": 5, "tool_mass_kg": 0.9}

# name, terms, {check id: (status, codes)}, carried lower bound, missing terms
CASES = [
    ("10 kg rating asked, no object: UR10 fits the search and nothing more",
     {**UR10, **F85, "required_rated_payload_kg": 10},
     {"rated_payload": ("pass", []), "gripper_payload": ("not_run", []),
      "arm_payload": ("unknown", ["PAYLOAD_TERMS_MISSING"])}, 0.9, ["mass of the workpiece"]),
    ("10 kg workpiece on a UR10: 10.9 kg before adapters, and too much for the 2F-85",
     {**UR10, **F85, "workpiece_mass_kg": 10},
     {"gripper_payload": ("fail", ["GRIPPER_PAYLOAD_EXCEEDED"]),
      "arm_payload": ("fail", ["ARM_PAYLOAD_EXCEEDED"])}, 10.9, []),
    ("10 kg workpiece on a UR10e: the arm can, the gripper still cannot",
     {**UR10E, **F85, "workpiece_mass_kg": 10},
     {"gripper_payload": ("fail", ["GRIPPER_PAYLOAD_EXCEEDED"]),
      "arm_payload": ("pass", [])}, 10.9, []),
    ("equal to the ratings passes",
     {**UR10, **F85, "workpiece_mass_kg": 5, "arm_rated_payload_kg": 5.9},
     {"gripper_payload": ("pass", []), "arm_payload": ("pass", [])}, 5.9, []),
    ("a gram over fails",
     {**UR10, **F85, "workpiece_mass_kg": 5.001},
     {"gripper_payload": ("fail", ["GRIPPER_PAYLOAD_EXCEEDED"]),
      "arm_payload": ("pass", [])}, 5.901, []),
    ("unknown tool mass is a missing term, not zero",
     {**UR10, **F85, "tool_mass_kg": None, "workpiece_mass_kg": 4},
     {"gripper_payload": ("pass", []), "arm_payload": ("unknown", ["PAYLOAD_TERMS_MISSING"])},
     4, ["mass of robotiq_2f85"]),
    ("the lower bound fails even with a term missing",
     {**UR10, **F85, "tool_mass_kg": None, "workpiece_mass_kg": 4,
      "arm_rated_payload_kg": 3},
     {"gripper_payload": ("pass", []), "arm_payload": ("fail", ["ARM_PAYLOAD_EXCEEDED"])},
     4, ["mass of robotiq_2f85"]),
    ("an adapter counts against the arm",
     {**UR10, **F85, "workpiece_mass_kg": 4.5,
      "adapters": [{"id": "plate", "mass_kg": 4.7}]},
     {"gripper_payload": ("pass", []), "arm_payload": ("fail", ["ARM_PAYLOAD_EXCEEDED"])},
     10.1, []),
    ("an adapter of unknown mass",
     {**UR10, **F85, "workpiece_mass_kg": 1, "adapters": [{"id": "changer"}]},
     {"gripper_payload": ("pass", []), "arm_payload": ("unknown", ["PAYLOAD_TERMS_MISSING"])},
     1.9, ["mass of changer"]),
    ("unknown ratings stay unknown",
     {"arm": "x", "gripper": "y", "tool_mass_kg": 1, "workpiece_mass_kg": 1,
      "required_rated_payload_kg": 5},
     {"rated_payload": ("unknown", []), "gripper_payload": ("unknown", ["GRIPPER_PAYLOAD_UNKNOWN"]),
      "arm_payload": ("unknown", ["ARM_PAYLOAD_UNKNOWN"])}, 2, []),
    ("an arm below the asked rating",
     {**UR10, "required_rated_payload_kg": 10.9},
     {"rated_payload": ("fail", ["ARM_RATED_PAYLOAD_BELOW_TASK"]),
      "gripper_payload": ("not_run", []),
      "arm_payload": ("unknown", ["PAYLOAD_TERMS_MISSING"])}, 0, ["mass of the workpiece"]),
]


def outcome(terms: dict) -> dict:
    found = check(Terms.model_validate(terms))
    return {"checks": {c.id: [c.status, [d.code for d in c.diagnostics]] for c in found.checks},
            "carried_lower_bound_kg": found.carried_lower_bound_kg,
            "missing_terms": list(found.missing_terms)}


@pytest.mark.parametrize("name, terms, checks, bound, missing", CASES,
                         ids=[case[0] for case in CASES])
def test_payload_rules(name, terms, checks, bound, missing):
    assert outcome(terms) == {
        "checks": {k: [status, codes] for k, (status, codes) in checks.items()},
        "carried_lower_bound_kg": pytest.approx(bound), "missing_terms": missing}


def test_the_unchecked_limits_are_always_named():
    found = check(Terms.model_validate({**UR10E, **F85, "workpiece_mass_kg": 1}))
    assert overall(found.checks) == "pass"
    assert "moments at the flange" in found.unchecked
    assert "bolt pattern of each mounting" in found.unchecked


def test_the_example_failure_carries_the_numbers():
    found = check(Terms.model_validate({**UR10E, **F85, "workpiece_mass_kg": 10}))
    failure = found.checks[0].diagnostics[0]
    assert (failure.code, failure.entity, failure.observed, failure.expected, failure.unit,
            failure.category) == ("GRIPPER_PAYLOAD_EXCEEDED", "robotiq_2f85", 10, "<= 5", "kg",
                                  "input")
    arm = check(Terms.model_validate({**UR10, **F85, "workpiece_mass_kg": 10})).checks[1]
    assert arm.diagnostics[0].evidence == "robotiq_2f85: 0.9 kg; workpiece: 10 kg"


@pytest.mark.parametrize("meaning, expected", [
    ("rated_payload", {"min_rated_payload_kg": 10}),
    ("workpiece_mass", {"workpiece_mass_kg": 10}),
])
def test_a_named_load_maps_to_one_field(meaning, expected):
    assert meaning_of(10, meaning) == expected


def test_an_unclear_load_is_one_question():
    question = meaning_of(10, "unspecified")
    assert isinstance(question, Question)
    assert question.field == "payload_meaning"
    assert question.options == ("rated_payload", "workpiece_mass")
    assert "10 kg" in question.question


def spec_with(task: dict, *extra: dict) -> dict:
    data = json.loads(json.dumps(REQUEST))
    data["task"] = task
    data["instances"] += list(extra)
    return data


def test_service_reads_the_spec(parts_catalog):
    service = Service(parts_catalog)
    found = service.check_task(spec_with({"workpiece_mass_kg": 10}))
    assert found.terms == Terms(arm="ur10e", arm_rated_payload_kg=12.5, gripper="robotiq_2f85",
                                gripper_rated_payload_kg=5, tool_mass_kg=0.9,
                                workpiece_mass_kg=10)
    assert [d.code for d in found.blocking] == ["GRIPPER_PAYLOAD_EXCEEDED"]
    assert [c.id for c in found.mounting] == ["mounting:arm", "mounting:gripper"]
    assert {c.status for c in found.mounting} == {"unknown"}
    assert found.mounting[1].diagnostics[0].code == "ATTACHMENT_EVIDENCE_MISSING"
    nominal = service.check_task(spec_with({"min_rated_payload_kg": 10}))
    assert nominal.blocking == []
    assert overall(nominal.checks) == "unknown"  # no claim about an unnamed object


def test_an_instance_between_arm_and_gripper_is_an_adapter(parts_catalog):
    data = spec_with({"workpiece_mass_kg": 2})
    data["instances"][2]["parent"] = {"instance": "changer", "frame": "flange"}
    data["instances"].insert(2, {
        "id": "changer", "source": {"kind": "local", "handle": "h_changer"},
        "parent": {"instance": "arm", "frame": "flange"},
        "transform": data["instances"][2]["transform"]})
    spec = Service(parts_catalog).spec  # local parts are checked by structure() only
    terms = Service(parts_catalog).payload_terms(spec(data))
    assert terms.adapters == (Adapter(id="changer", mass_kg=None),)
    found = check(terms)
    assert found.missing_terms == ("mass of changer",)


def test_the_shared_cases_are_current():
    text = json.dumps([{"name": name, "terms": terms, "expected": {
        "checks": {k: [status, codes] for k, (status, codes) in checks.items()},
        "carried_lower_bound_kg": bound, "missing_terms": missing}}
        for name, terms, checks, bound, missing in CASES], indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        CASES_FILE.write_text(text, encoding="utf-8")
    assert CASES_FILE.read_text(encoding="utf-8") == text, \
        f"run RDSA_WRITE_CASES=1 pytest {Path(__file__).name} to write {CASES_FILE.name}"
