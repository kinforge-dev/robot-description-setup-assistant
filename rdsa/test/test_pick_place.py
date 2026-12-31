"""The pick-and-place task and its catalog screen (#326), against a synthetic catalog.

The expected flange positions are worked out by hand below, not by the code under test: with
the workpiece frame upright at p, a grasp 0.3 m above it pointing down (roll 180°) and a tool
0.3 m long, the flange is at p + (0, 0, 0.6).

RDSA_WRITE_CASES=1 writes the examples under schemas/examples/pick-place/, the schema file and
frontend/src/__tests__/pickPlaceCases.json, which the browser's port runs too.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

import pytest
from pydantic import ValidationError
from rdsa.applications.pick_place import PickPlaceTask, normalize, screen
from rdsa.catalog.files import Part, Specifications

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "schemas" / "examples" / "pick-place"
SCHEMA_FILE = ROOT / "schemas" / "pick-place-task-1.schema.json"
CASES_FILE = ROOT / "frontend" / "src" / "__tests__" / "pickPlaceCases.json"
REVISION = "sha256:synthetic000001"


def part(id: str, type: str = "arm", **specs: float) -> Part:
    return Part(id=id, name=id.replace("_", " ").title(), brand="synthetic", type=type,
                description="", specifications=Specifications(**specs), image=Path(),
                package="synthetic_descriptions", xacro="urdf/all.xacro", macro=id,
                prefix="prefix", flange="tool0")


# Exact boundaries, unknowns and failures. The catalog writes zero for "not known".
CATALOG = [
    part("arm_20kg", axes=6, payload_kg=20, reach_mm=2000),
    part("arm_21kg", axes=6, payload_kg=21, reach_mm=2000),
    part("arm_25kg_short", axes=6, payload_kg=25, reach_mm=1600),
    part("arm_30kg_mid", axes=6, payload_kg=30, reach_mm=1700),
    part("arm_50kg_long", axes=6, payload_kg=50, reach_mm=2600),
    part("arm_no_payload", axes=6, reach_mm=2500),
    part("arm_no_reach", axes=6, payload_kg=30),
    part("scara_30kg", axes=4, payload_kg=30, reach_mm=2500),
    part("vacuum_6kg", type="end_effector", payload_kg=20, weight_kg=6),
]

# The epic's incomplete case: 15 kg cartons, a 6 kg tool, an adapter of unknown mass, from an
# 850 mm conveyor to a stack up to 2.1 m. No orientation, grasp or tool offset yet.
INCOMPLETE = {
    "schema": "rdsa.pick-place-task", "version": "1.0", "id": "conveyor_to_pallet_draft",
    "units": {"length": "mm", "angle": "deg"},
    "workpiece": {"mass_kg": 15, "size": [400, 300, 300]},
    "tool": {"gripper": "vacuum_6kg"},
    "adapters": [{"id": "adapter_plate"}],
    "bases": [{"id": "floor", "pose": {"xyz": [0, 0, 0], "rpy": [0, 0, 0]}}],
    "surfaces": [{"id": "conveyor", "top_z": 850, "note": "belt top"},
                 {"id": "pallet", "top_z": 150, "note": "stack up to 2100 mm"}],
    "waypoints": [
        {"id": "pick", "kind": "pick", "frame": "workpiece", "surface": "conveyor",
         "pose": {"xyz": [1500, -600, 850]}},
        {"id": "place_top", "kind": "place", "frame": "workpiece", "surface": "pallet",
         "stack_level": 5, "pose": {"xyz": [200, 1400, 1775]}},
    ],
    "arm": {"axes": 6},
    "notes": "Synthetic example of #326; no real cell.",
}

LAYER = 325  # mm: six layers of 300 mm cartons and gaps, from 150 mm to 2100 mm
COMPLETE = {
    "schema": "rdsa.pick-place-task", "version": "1.0", "id": "conveyor_to_pallet",
    "units": {"length": "mm", "angle": "deg"},
    "workpiece": {"mass_kg": 15, "size": [400, 300, 300],
                  "grasp": {"xyz": [0, 0, 300], "rpy": [180, 0, 0]}},
    "tool": {"gripper": "vacuum_6kg", "tcp": {"xyz": [0, 0, 300], "rpy": [0, 0, 0]}},
    "adapters": [{"id": "adapter_plate", "mass_kg": 1.5}],
    "bases": [
        {"id": "floor", "pose": {"xyz": [0, 0, 0], "rpy": [0, 0, 0]}},
        {"id": "pedestal_500", "pose": {"xyz": [-800, 0, 500], "rpy": [0, 0, 90]},
         "note": "500 mm pedestal, 0.8 m back"},
    ],
    "surfaces": INCOMPLETE["surfaces"],
    "waypoints": [
        {"id": "approach", "kind": "approach", "frame": "tcp",
         "pose": {"xyz": [1500, -600, 1350], "rpy": [180, 0, 0]},
         "tolerance": {"position": 1, "orientation": 2}},
        {"id": "pick", "kind": "pick", "frame": "workpiece", "surface": "conveyor",
         "pose": {"xyz": [1500, -600, 850], "rpy": [0, 0, 0]},
         "tolerance": {"position": 1, "orientation": 2}},
        {"id": "retreat", "kind": "retreat", "frame": "tcp",
         "pose": {"xyz": [1500, -600, 1450], "rpy": [180, 0, 0]}},
        *({"id": f"place_{k}", "kind": "place", "frame": "workpiece", "surface": "pallet",
           "stack_level": k, "pose": {"xyz": [200, 1400, 150 + LAYER * k], "rpy": [0, 0, 90]},
           "tolerance": {"position": 2, "orientation": 2}} for k in range(6)),
    ],
    "arm": {"axes": 6},
    "notes": "Synthetic example of #326; no real cell.",
}


def in_metres(task: dict) -> dict:
    """The same task written in metres, by hand-written factors."""
    out = json.loads(json.dumps(task))
    out["units"] = {**out["units"], "length": "m"}
    out["id"] = task["id"] + "_m"

    def m(values):
        return [v / 1000 for v in values]

    wp = out["workpiece"]
    wp["size"] = m(wp["size"])
    if "grasp" in wp:
        wp["grasp"]["xyz"] = m(wp["grasp"]["xyz"])
    if "tcp" in out["tool"]:
        out["tool"]["tcp"]["xyz"] = m(out["tool"]["tcp"]["xyz"])
    for b in out["bases"]:
        b["pose"]["xyz"] = m(b["pose"]["xyz"])
    for s in out["surfaces"]:
        s["top_z"] = s["top_z"] / 1000
    for w in out["waypoints"]:
        w["pose"]["xyz"] = m(w["pose"]["xyz"])
        if "tolerance" in w:
            w["tolerance"]["position"] = w["tolerance"]["position"] / 1000
    return out


def run(task: dict, catalog=CATALOG):
    return screen(PickPlaceTask.model_validate(task), catalog, REVISION)


def by_id(result):
    return {c.id: c for c in (*result.candidates, *result.excluded)}


def check(candidate, check_id):
    return next(c for c in candidate.checks if c.id == check_id)


# Acceptance 1: 15 + 6 is at least 21 kg before adapters ---------------------------------------

def test_fifteen_and_six_carry_at_least_21_kg_before_the_adapter():
    result = run(INCOMPLETE)
    assert result.carried_lower_bound_kg == 21
    assert result.missing_terms == ("mass of adapter_plate",)
    found = by_id(result)
    assert found["arm_20kg"].status == "excluded"
    assert [d.code for d in check(found["arm_20kg"], "arm_payload").diagnostics] == [
        "ARM_PAYLOAD_EXCEEDED"]
    # Equal to the bound, a larger arm and an unknown rating all stay open, never pass.
    for arm in ("arm_21kg", "arm_50kg_long", "arm_no_payload"):
        assert found[arm].status == "incomplete", arm
        assert check(found[arm], "arm_payload").status == "unknown"
    # Wrist load and the pose study are never decided by the screen.
    for c in result.candidates:
        assert check(c, "wrist_load").status == "unknown"
        assert check(c, "pose_study").status == "not_run"
    assert any("wrist load" in r for r in result.remaining)


def test_a_known_adapter_decides_the_exact_boundary():
    zero = {**COMPLETE, "adapters": [{"id": "adapter_plate", "mass_kg": 0}]}
    assert check(by_id(run(zero))["arm_21kg"], "arm_payload").status == "pass"
    gram = {**COMPLETE, "adapters": [{"id": "adapter_plate", "mass_kg": 0.001}]}
    found = by_id(run(gram))["arm_21kg"]
    assert (found.status, check(found, "arm_payload").status) == ("excluded", "fail")


def test_the_gripper_is_checked_on_its_own():
    result = run(COMPLETE)
    assert result.gripper.status == "pass"  # 15 kg within the 20 kg grip
    heavy = run({**COMPLETE, "workpiece": {**COMPLETE["workpiece"], "mass_kg": 22}})
    assert heavy.gripper.status == "fail"
    assert [d.code for d in heavy.gripper.diagnostics] == ["GRIPPER_PAYLOAD_EXCEEDED"]
    # The arm's rating is a different question: the 50 kg arm still carries 29.5 kg.
    assert check(by_id(heavy)["arm_50kg_long"], "arm_payload").status == "pass"


def test_an_unknown_rating_is_not_zero():
    result = run(COMPLETE)
    found = by_id(result)["arm_no_payload"]
    assert found.status == "incomplete"
    assert check(found, "arm_payload").status == "unknown"
    assert found.rated_payload_kg is None
    reach = by_id(result)["arm_no_reach"]
    assert (reach.status, check(reach, "reach_screen").status) == ("incomplete", "unknown")


# Acceptance 2: missing tool offset or orientation asks precisely -----------------------------

def test_the_draft_asks_for_one_field_and_lists_the_pose_inputs():
    result = run(INCOMPLETE)
    assert result.question is not None
    assert result.question.field == "adapters[0].mass_kg"
    assert result.question.unit == "kg"
    fields = [c.field for c in result.clarifications]
    for wanted in ("tool.tcp", "workpiece.grasp", "waypoints[0].pose.rpy",
                   "waypoints[1].pose.rpy"):
        assert wanted in fields
    tcp = next(c for c in result.clarifications if c.field == "tool.tcp")
    assert "flange frame" in tcp.question and "mm and deg" in tcp.unit
    assert "pose analysis" in tcp.needed_for
    # No reach conclusion without the tool and orientation.
    for c in result.candidates:
        assert check(c, "reach_screen").status == "unknown"


def test_a_missing_tool_offset_alone_is_the_question():
    task = json.loads(json.dumps(COMPLETE))
    del task["tool"]["tcp"]
    result = run(task)
    assert result.question.field == "tool.tcp"
    assert result.question.blocks  # it leaves candidates open


def test_a_missing_orientation_alone_is_the_question():
    task = json.loads(json.dumps(COMPLETE))
    del task["waypoints"][0]["pose"]["rpy"]
    result = run(task)
    assert result.question.field == "waypoints[0].pose.rpy"
    assert "approach" in result.question.question


def test_a_long_tool_bounds_the_reach_without_an_orientation():
    """Without the orientation the flange is within the tool's length of the TCP: an arm far
    short of the TCP fails anyway, one near it stays unknown."""
    task = json.loads(json.dumps(COMPLETE))
    for w in task["waypoints"]:
        w["frame"] = "tcp"
        w["pose"].pop("rpy")
    found = by_id(run(task))
    assert check(found["arm_25kg_short"], "reach_screen").status == "unknown"
    far = {**task, "waypoints": [{**task["waypoints"][0],
                                  "pose": {"xyz": [3500, 0, 1000]}}]}
    found = by_id(run(far))
    assert check(found["arm_50kg_long"], "reach_screen").status == "fail"  # 3.2 m > 2.6 m


def test_a_surface_height_is_not_a_target():
    task = PickPlaceTask.model_validate(COMPLETE)
    norm = normalize(task)
    # The pick target is the TCP 0.3 m above the workpiece frame, not the 850 mm belt top.
    assert norm.tcp_in_world["pick"][:3] == pytest.approx((1.5, -0.6, 1.15), abs=1e-12)
    low = json.loads(json.dumps(COMPLETE))
    low["waypoints"][1]["pose"]["xyz"][2] = 800
    assert [d.code for d in run(low).diagnostics] == ["TASK_POSE_BELOW_SURFACE"]


# Acceptance 3: mm and m give identical transforms; everything is traced -----------------------

def test_mm_and_metres_give_identical_transforms():
    for task in (COMPLETE, INCOMPLETE):
        mm = normalize(PickPlaceTask.model_validate(task))
        m = normalize(PickPlaceTask.model_validate(in_metres(task)))
        assert mm.tcp_in_world == m.tcp_in_world
        assert mm.flange_in_world == m.flange_in_world
        assert {k: v for k, v in mm.task.items() if k != "id"} == \
            {k: v for k, v in m.task.items() if k != "id"}


def test_the_same_screen_in_mm_and_metres():
    mm, m = run(COMPLETE), run(in_metres(COMPLETE))
    assert [(c.id, c.status) for c in mm.candidates] == [(c.id, c.status) for c in m.candidates]
    assert [(c.id, c.status) for c in mm.excluded] == [(c.id, c.status) for c in m.excluded]


def test_flange_targets_match_the_hand_worked_values():
    norm = normalize(PickPlaceTask.model_validate(COMPLETE))
    for k in range(6):
        flange = norm.flange_in_world[f"place_{k}"]
        assert flange[:3] == pytest.approx((0.2, 1.4, 0.15 + 0.325 * k + 0.6), abs=1e-12)
        # TCP down, tool straight: the flange's z points down too.
        assert flange[11] == pytest.approx(-1.0, abs=1e-12)
    assert norm.flange_in_world["approach"][:3] == pytest.approx((1.5, -0.6, 1.65), abs=1e-12)


def test_degrees_and_radians_agree():
    rad = json.loads(json.dumps(COMPLETE))
    rad["units"]["angle"] = "rad"
    for pose in [rad["workpiece"]["grasp"], rad["tool"]["tcp"],
                 *(b["pose"] for b in rad["bases"]), *(w["pose"] for w in rad["waypoints"])]:
        pose["rpy"] = [math.radians(v) for v in pose["rpy"]]
    for w in rad["waypoints"]:
        if "tolerance" in w:
            w["tolerance"]["orientation"] = math.radians(w["tolerance"]["orientation"])
    a = normalize(PickPlaceTask.model_validate(COMPLETE)).flange_in_world
    b = normalize(PickPlaceTask.model_validate(rad)).flange_in_world
    for key in a:
        assert a[key] == pytest.approx(b[key], abs=1e-12)


def test_reach_is_screened_per_base_and_the_best_base_counts():
    result = run(COMPLETE)
    found = by_id(result)
    # Hand-worked radial distances: from the floor, the pick is hypot(1.5, 0.6) = 1.6155 m;
    # from the pedestal 0.8 m back, hypot(2.3, 0.6) = 2.3770 m.
    short = found["arm_25kg_short"]
    assert short.status == "excluded"
    assert {b.base: b.status for b in short.bases} == {"floor": "fail", "pedestal_500": "fail"}
    floor = next(b for b in short.bases if b.base == "floor")
    assert floor.worst_waypoint in ("approach", "pick", "retreat")
    assert floor.radial_m == pytest.approx(math.hypot(1.5, 0.6), abs=1e-12)
    mid = found["arm_30kg_mid"]
    assert {b.base: b.status for b in mid.bases} == {"floor": "pass", "pedestal_500": "fail"}
    assert mid.status == "candidate"
    pedestal = next(b for b in mid.bases if b.base == "pedestal_500")
    assert pedestal.radial_m == pytest.approx(math.hypot(2.3, 0.6), abs=1e-12)
    assert found["arm_50kg_long"].status == "candidate"
    assert found["scara_30kg"].status == "excluded"
    assert check(found["scara_30kg"], "filter:axes").status == "fail"


def test_every_candidate_and_exclusion_is_traced():
    result = run(COMPLETE)
    assert result.catalog_revision == REVISION
    assert result.task_sha256.startswith("sha256:")
    for c in (*result.candidates, *result.excluded):
        rules = {row.check: row for row in c.trace}
        assert "arm_payload" in rules and "wrist_load" in rules
        assert rules["arm_payload"].source == \
            f"catalog.yaml of synthetic_descriptions: {c.id}.payload_kg"
        assert rules["arm_payload"].rule.endswith("(#242)")
        for failed in (ch for ch in c.checks if ch.status == "fail"):
            assert failed.diagnostics, (c.id, failed.id)
            assert any(row.check.startswith(failed.id) and row.status == "fail"
                       for row in c.trace), (c.id, failed.id)


def test_the_screen_is_advisory():
    result = run(COMPLETE)
    assert all(c.status != "excluded" for c in result.candidates)
    assert any("manufacturer" in r for r in result.remaining)
    assert any("collisions" in r for r in result.remaining)


def test_invalid_tasks_are_refused():
    with pytest.raises(ValidationError, match="upright base"):
        PickPlaceTask.model_validate({"bases": [{"id": "b", "pose": {"xyz": [0, 0, 0]}}]})
    with pytest.raises(ValidationError, match="surface"):
        PickPlaceTask.model_validate({"waypoints": [
            {"id": "w", "kind": "pick", "frame": "tcp", "surface": "nowhere",
             "pose": {"xyz": [0, 0, 0]}}]})
    with pytest.raises(ValidationError, match="twice"):
        PickPlaceTask.model_validate({"adapters": [{"id": "a"}, {"id": "a"}]})
    with pytest.raises(ValidationError):
        PickPlaceTask.model_validate({"units": {"length": "inch"}})


# Files: examples, the schema, and the browser's cases -----------------------------------------

def _files() -> dict[Path, str]:
    def text(data) -> str:
        return json.dumps(data, indent=2) + "\n"

    files = {
        EXAMPLES / "conveyor-to-pallet-draft.json": text(INCOMPLETE),
        EXAMPLES / "conveyor-to-pallet.json": text(COMPLETE),
        EXAMPLES / "conveyor-to-pallet-metres.json": text(in_metres(COMPLETE)),
        SCHEMA_FILE: text(PickPlaceTask.model_json_schema(by_alias=True)),
    }
    cases = []
    for name, task in (("draft", INCOMPLETE), ("complete", COMPLETE),
                       ("complete in metres", in_metres(COMPLETE))):
        result = run(task)
        cases.append({
            "name": name, "task": task,
            "carried_lower_bound_kg": result.carried_lower_bound_kg,
            "gripper": result.gripper.status,
            "question": result.question.field if result.question else None,
            "clarifications": [c.field for c in result.clarifications],
            "flange_in_world": result.normalized.flange_in_world,
            "candidates": {c.id: {"status": c.status,
                                  "checks": {ch.id: ch.status for ch in c.checks}}
                           for c in (*result.candidates, *result.excluded)},
        })
    catalog = [{"id": p.id, "type": p.type, "brand": p.brand, "package": p.package,
                "specifications": {"axes": p.specifications.axes,
                                   "payload_kg": p.specifications.payload_kg,
                                   "reach_mm": p.specifications.reach_mm,
                                   "weight_kg": p.specifications.weight_kg,
                                   "collaborative": p.specifications.collaborative}}
               for p in CATALOG]
    files[CASES_FILE] = text({"catalog": catalog, "cases": cases})
    return files


def test_the_files_are_current():
    for path, text in _files().items():
        if os.environ.get("RDSA_WRITE_CASES"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        assert path.read_text(encoding="utf-8") == text, (
            f"run RDSA_WRITE_CASES=1 pytest {Path(__file__).name} to write {path.name}")


def test_the_examples_are_valid_tasks():
    for path in sorted(EXAMPLES.glob("*.json")):
        PickPlaceTask.model_validate_json(path.read_text(encoding="utf-8"))


# The same screen for agents and the web app ----------------------------------------------------

class _Catalog:
    parts = CATALOG

    def get(self, part_id):
        return next((p for p in CATALOG if p.id == part_id), None)


def test_the_service_refuses_an_invalid_task_with_its_field():
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.service import Service

    with pytest.raises(DiagnosticError) as error:
        Service(_Catalog()).screen_pick_place({"units": {"length": "inch"}})
    first = error.value.diagnostics[0]
    assert (first.code, first.path, first.category) == ("TASK_INVALID", "units.length", "input")
    with pytest.raises(DiagnosticError, match="PART_CATALOG_CHANGED"):
        Service(_Catalog()).screen_pick_place(COMPLETE, catalog_revision="sha256:other")


def test_the_mcp_tool_asks_for_the_next_field(tmp_path):
    from rdsa.mcp.tools import TOOLS, Context, ScreenInput
    from rdsa.service import Service

    context = Context(load_catalog=_Catalog, _service=Service(_Catalog()))
    tool = TOOLS["screen_pick_place"]
    assert tool.read_only
    draft = tool.run(context, ScreenInput(task=INCOMPLETE))
    assert draft.status == "needs_input"
    assert draft.needs.field == "task.adapters[0].mass_kg"
    assert draft.result.carried_lower_bound_kg == 21
    done = tool.run(context, ScreenInput(task=COMPLETE))
    assert done.status == "ok" and done.needs is None
    assert "2 candidates" in done.summary
    # One normalized request: the browser sends the same JSON to the same rules.
    assert done.result.task_sha256 == run(COMPLETE).task_sha256


def test_the_http_route_gives_the_same_screen():
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from rdsa.server.app import create_app
    from rdsa.service import Service

    service = Service(_Catalog())
    client = TestClient(create_app(_Catalog(), service=service))  # type: ignore[arg-type]
    answer = client.post("/api/tasks/pick-place/screen", json=COMPLETE)
    assert answer.status_code == 200
    assert answer.json()["task_sha256"] == run(COMPLETE).task_sha256
    bad = client.post("/api/tasks/pick-place/screen", json={"units": {"length": "inch"}})
    assert bad.status_code == 422
    assert bad.json()["detail"][0]["code"] == "TASK_INVALID"
