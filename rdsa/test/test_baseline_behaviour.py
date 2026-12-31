"""Five answers that later changes must keep (#465), through the Python Client and, where the
CLI has the command, through rdsa's CLI, against fixtures/surface/behaviour.json:

- a valid read (search_parts),
- a missing engineering fact (draft_questions on a draft whose STL has no unit),
- a request blocked by policy (create_draft in a read-only session),
- a stale revision (edit_draft from an old revision),
- an explicit environment failure (search_parts when the catalog cannot be read).

An answer is kept as its status, outcome, exit code, the field it asks for, its result's field
names and each diagnostic's code, category, path and entity. Wording is left out. Diagnostics
of category environment are left out of the valid read, because they say what this computer
has installed. The bugs reviewed in #446 are fixed and none is recorded here.

    RDSA_UPDATE_BASELINE=1 python -m pytest test/test_baseline_behaviour.py

writes the fixture again; a pull request that does so says why.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from local_fixtures import stl
from rdsa.api import OUTCOMES, Client, outcome

FIXTURE = Path(__file__).with_name("fixtures") / "surface" / "behaviour.json"
ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "rdsa_parts" / "catalog.yaml"
ARM = yaml.safe_load((ROOT / "schemas/examples/robot-definition/two_link_arm.yaml").read_text())
READ = {"type": "arm", "min_rated_payload_kg": 10}


def kept(envelope: Any, environment: bool = True) -> dict[str, Any]:
    found = outcome(envelope)
    result = envelope.result.model_dump(by_alias=True) if envelope.result is not None else {}
    return {"status": envelope.status, "outcome": found, "exit_code": OUTCOMES[found],
            "needs": envelope.needs.field if envelope.needs else None,
            "result_fields": sorted(result),
            "diagnostics": [{"code": d.code, "category": d.category, "path": d.path,
                             "entity": d.entity} for d in envelope.diagnostics
                            if environment or d.category != "environment"]}


def cli(argv: list[str], environment: bool = True) -> dict[str, Any]:
    """The real command in a process of its own: it writes to file descriptor 1."""
    done = subprocess.run([sys.executable, "-m", "rdsa.cli", *argv], cwd=ROOT / "rdsa",
                          capture_output=True, text=True, check=False)
    document = json.loads(done.stdout)
    return {"exit_code": done.returncode, "outcome": document["outcome"],
            "status": document.get("status"),
            "codes": [d["code"] for d in document.get("diagnostics", [])
                      if environment or d.get("category") != "environment"]}


@pytest.fixture
def folders(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    (inputs / "arm" / "meshes").mkdir(parents=True)
    (inputs / "arm" / "meshes" / "base.stl").write_bytes(stl(100, 100, 100))
    (inputs / "arm" / "meshes" / "link1.stl").write_bytes(stl(200, 40, 40))
    outputs.mkdir()
    return inputs, outputs


def answers(folders: tuple[Path, Path], tmp_path: Path) -> dict[str, Any]:
    inputs, outputs = folders
    with Client([CATALOG], inputs, outputs) as c:
        read = kept(c.call("search_parts", READ), environment=False)
        assert c.call("create_draft", {"project": "cell", "id": "cell"}).status == "ok"
        made = c.call("edit_draft", {"project": "cell", "expected_revision": 1, "edits": [
            {"op": "create", "path": "two_link_arm", "value": ARM}]})
        assert made.status == "ok", made.diagnostics
        missing = kept(c.call("draft_questions", {"project": "cell",
                                                  "component": "two_link_arm"}))
        stale = kept(c.call("edit_draft", {"project": "cell", "expected_revision": 1, "edits": [
            {"op": "set", "path": "two_link_arm/links/link1/geometry/body/mesh/unit",
             "value": "mm"}]}))
    with Client([CATALOG], inputs, None) as c:
        blocked = kept(c.call("create_draft", {"project": "other", "id": "other"}))
    absent = tmp_path / "no" / "catalog.yaml"
    with Client([absent]) as c:
        environment = kept(c.call("search_parts", READ))
    sets = [f"--set={key}={value}" for key, value in READ.items()]
    return {
        "valid_read": {"python": read, "cli": cli(["--catalog-file", str(CATALOG), "search",
                                                   *sets], environment=False)},
        "missing_fact": {"python": missing},
        "blocked_by_policy": {"python": blocked},
        "stale_revision": {"python": stale},
        "environment_failure": {"python": environment,
                                "cli": cli(["--catalog-file", str(absent), "search", *sets])},
    }


def test_the_five_baseline_answers_are_the_recorded_ones(folders, tmp_path):
    found = answers(folders, tmp_path)
    if os.environ.get("RDSA_UPDATE_BASELINE") == "1":
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(found, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for case in sorted(set(found) | set(recorded)):
        assert found.get(case) == recorded.get(case), (
            f"{case} answers differently from fixtures/surface/behaviour.json (#465). If that "
            "is intended, write it again with RDSA_UPDATE_BASELINE=1 and say why in the pull "
            "request.")


def test_the_python_and_cli_answers_agree():
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for case in ("valid_read", "environment_failure"):
        python, cli_ = recorded[case]["python"], recorded[case]["cli"]
        assert (python["outcome"], python["exit_code"]) == (cli_["outcome"], cli_["exit_code"])
        assert [d["code"] for d in python["diagnostics"]] == cli_["codes"]


def test_each_case_shows_what_it_stands_for():
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert recorded["valid_read"]["python"]["outcome"] == "ok"
    assert recorded["missing_fact"]["python"]["outcome"] == "needs_input"
    assert recorded["missing_fact"]["python"]["needs"].endswith("/mesh/unit")
    assert recorded["blocked_by_policy"]["python"]["outcome"] == "policy_refused"
    assert recorded["stale_revision"]["python"]["diagnostics"][0]["code"] == \
        "PROJECT_REVISION_CONFLICT"
    assert recorded["environment_failure"]["python"]["outcome"] == "toolchain_unavailable"
