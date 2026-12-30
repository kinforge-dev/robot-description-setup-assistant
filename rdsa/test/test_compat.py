"""Compatibility records, badges, submission review, promotion and withdrawal (#324)."""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest
from rdsa.components import (
    CatalogProvider,
    ComponentError,
    DirectoryProvider,
    Registry,
    Workcell,
    seal,
)
from rdsa.components.compat import (
    DEFAULT_PROFILES,
    DISCLAIMER,
    approve,
    catalog_badges,
    matrix,
    public_index,
    read_records,
    record_for,
    review,
    withdraw,
    write_records,
)
from rdsa.components.workcell import LOCK, WORKCELL

FIXTURE = Path(__file__).parent / "fixtures" / "components"
ROOT = Path(__file__).resolve().parents[2]
PIN = "0123456789abcdef0123456789abcdef01234567"


def arm_release(registry: Path, release: str = "1.0.0", collision: str = "0.1") -> Path:
    folder = registry / "acme" / "arm" / release
    (folder / "meshes").mkdir(parents=True, exist_ok=True)
    (folder / "meshes/collision.stl").write_text(f"solid c\nvertex 0 0 {collision}\nendsolid c\n")
    (folder / "meshes/visual.stl").write_text("solid v\nendsolid v\n")
    (folder / "arm.urdf").write_text('<robot name="arm"><link name="base"/></robot>\n')
    (folder / "LICENSE").write_text("BSD-3-Clause, sample terms of the RDSA tests\n")
    (folder / "component.json").write_text(json.dumps({
        "schema": "rdsa.component", "version": "1.0", "namespace": "acme", "name": "arm",
        "release": release, "type": "arm", "frames": {"mount": "base", "flange": "tool0"},
        "origins": [{"kind": "git", "url": "https://example.com/acme/arm.git", "commit": PIN},
                    {"kind": "directory", "url": "file:///home/someone/private/arm"}],
        "redistribution": {"policy": "allowed", "license": "BSD-3-Clause"}}))
    seal(folder)
    return folder


def submission(folder: Path, **changes) -> Path:
    data = json.loads((folder / "component.json").read_text())
    (folder / "submission.json").write_text(json.dumps({
        "schema": "rdsa.component-submission", "version": "1.0",
        "component": f"{data['namespace']}/{data['name']}", "release": data["release"],
        "origin": {"url": "https://example.com/acme/arm.git"},
        "terms": {"license": "BSD-3-Clause"},
        "required_files": ["arm.urdf", "meshes/collision.stl"],
        "frames": data["frames"], "neutral_pose": {"joint_1": 0.0},
        "source_pins": [{"repository": "https://example.com/acme/arm.git", "commit": PIN}],
        "redistribution": "bundle"} | changes))
    return folder


def component(registry: Path, release: str = "1.0.0"):
    return DirectoryProvider("acme", registry).get("acme/arm", release)


def evidence_file(folder: Path, name: str, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)
    return folder / name


def results(registry: Path, evidence: Path):
    arm = component(registry)
    return [
        record_for(arm, "ros2-jazzy", "jazzy", "build-and-launch", "2026-12-30",
                   "rdsa-verify 1.0", "pass", evidence=evidence_file(
                       evidence, "jazzy.json", '{"status": "pass"}'), base=evidence),
        record_for(arm, "mujoco", "3", "pose-parity", "2026-12-30", "rdsa-verify 1.0",
                   "fail", evidence=evidence_file(evidence, "mujoco.json",
                                                  '{"status": "fail"}'), base=evidence),
    ]


def statuses(badges) -> dict[str, str]:
    return {b.profile: b.status for b in badges}


def test_sample_arm_matrix_and_stale_after_a_collision_change(tmp_path):
    registry = tmp_path / "registry"
    arm_release(registry)
    evidence = tmp_path / "evidence"
    records = results(registry, evidence)
    write_records(tmp_path / "records.json", records)
    records = read_records(tmp_path / "records.json")
    badges = matrix([component(registry)], records, evidence=evidence)["acme/arm"]
    assert statuses(badges) == {"ros2-jazzy": "pass", "ros2-humble": "not_run",
                                "mujoco": "fail", "isaac-sim": "not_run"}
    jazzy = badges[0]
    assert (jazzy.evidence, jazzy.scenario, jazzy.revision) == (
        "jazzy.json", "build-and-launch", component(registry).revision)
    assert badges[2].evidence == "mujoco.json"  # separate evidence per profile

    # The collision mesh changes: a new revision, and every earlier result that read the
    # geometry is stale, not carried over.
    shutil.rmtree(registry / "acme/arm/1.0.0")
    arm_release(registry, collision="0.2")
    changed = matrix([component(registry)], records, evidence=evidence)["acme/arm"]
    assert statuses(changed) == {"ros2-jazzy": "stale", "ros2-humble": "not_run",
                                 "mujoco": "stale", "isaac-sim": "not_run"}
    assert changed[0].reason == "geometry changed since this result"


def test_a_documentation_change_keeps_results_that_did_not_read_it(tmp_path):
    registry = tmp_path / "registry"
    arm_release(registry)
    evidence = tmp_path / "evidence"
    records = results(registry, evidence)
    (registry / "acme/arm/1.0.0/LICENSE").write_text("BSD-3-Clause, reworded\n")
    seal(registry / "acme/arm/1.0.0")
    badges = matrix([component(registry)], records, evidence=evidence)["acme/arm"]
    assert statuses(badges)["ros2-jazzy"] == "pass"


def test_missing_evidence_never_shows_a_pass(tmp_path):
    registry = tmp_path / "registry"
    arm_release(registry)
    evidence = tmp_path / "evidence"
    records = results(registry, evidence)
    assert statuses(matrix([component(registry)], records)["acme/arm"])["ros2-jazzy"] \
        == "unknown"  # no evidence folder
    (evidence / "jazzy.json").write_text('{"status": "pass", "edited": true}')
    badge = matrix([component(registry)], records, evidence=evidence)["acme/arm"][0]
    assert badge.status == "unknown" and "differs" in badge.reason
    (evidence / "jazzy.json").unlink()
    assert matrix([component(registry)], records, evidence=evidence)["acme/arm"][0].status \
        == "unknown"
    claim = record_for(component(registry), "isaac-sim", "4.5", "spawn", "2026-12-29",
                       "author", "pass", source="author_claim")
    badge = matrix([component(registry)], [claim], evidence=evidence)["acme/arm"][3]
    assert badge.status == "claimed" and "not tested independently" in badge.reason
    other = record_for(component(registry), "ros2-jazzy", "humble", "x", "2026-12-30",
                       "v", "pass", evidence=evidence_file(evidence, "h.json", "{}"),
                       base=evidence)
    assert matrix([component(registry)], [other], evidence=evidence)["acme/arm"][0].status \
        == "not_run"  # a result for another target version does not count


def test_review_accepts_a_clean_submission(tmp_path):
    folder = submission(arm_release(tmp_path / "registry"))
    found = review(folder)
    assert found.status == "accepted", [d.code for d in found.findings]
    approval = approve(found, "maintainer", promote=True)
    assert approval.revision == component(tmp_path / "registry").revision


@pytest.mark.parametrize(("change", "code"), [
    ("doctype", "SUBMISSION_XML_ENTITY"),
    ("executable", "SUBMISSION_EXECUTABLE"),
    ("script", "SUBMISSION_FILE_TYPE"),
    ("env", "SUBMISSION_XACRO_EXPRESSION"),
    ("pin", "SUBMISSION_PIN_INVALID"),
    ("geometry", "SUBMISSION_GEOMETRY_INCLUDED"),
    ("mesh", "COMPONENT_ASSET_CHANGED"),
    ("link", "SUBMISSION_LINK"),
])
def test_review_rejects(tmp_path, change, code):
    folder = arm_release(tmp_path / "registry")
    extra = {}
    if change == "doctype":
        (folder / "arm.urdf").write_text('<!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
                                         '<robot name="&x;"/>')
        seal(folder)
    elif change == "executable":
        os.chmod(folder / "arm.urdf", 0o755)
    elif change == "script":
        (folder / "install.py").write_text("import os\n")
    elif change == "env":
        (folder / "arm.xacro").write_text('<robot><link name="$(env HOME)"/></robot>')
        seal(folder)
    elif change == "pin":
        extra = {"source_pins": [{"repository": "https://example.com/x", "commit": "main"}]}
    elif change == "geometry":
        extra = {"redistribution": "metadata-only"}
    elif change == "mesh":
        (folder / "meshes/collision.stl").write_text("altered after sealing")
    elif change == "link":
        (folder / "extra.stl").symlink_to(folder / "meshes/visual.stl")
    found = review(submission(folder, **extra))
    assert found.status == "rejected"
    assert code in {d.code for d in found.findings}
    with pytest.raises(ComponentError):
        approve(found, "maintainer")
    # Nothing in the submission ran: the entity was not expanded, no file was read for it.
    assert not (tmp_path / "passwd").exists()


def test_metadata_only_submission_and_public_index(tmp_path):
    registry = tmp_path / "registry"
    folder = arm_release(registry)
    data = json.loads((folder / "component.json").read_text())
    data["redistribution"] = {"policy": "blocked", "license": "Proprietary sample terms"}
    (folder / "component.json").write_text(json.dumps(data))
    seal(folder)
    metadata = tmp_path / "submitted"
    metadata.mkdir()
    shutil.copy(folder / "component.json", metadata / "component.json")
    found = review(submission(metadata, redistribution="metadata-only",
                              required_files=["arm.urdf"]))
    assert found.status == "accepted", [d.code for d in found.findings]

    local = tmp_path / "local"
    arm_release(local, "2.0.0")
    arm = component(registry)
    own = DirectoryProvider("mine", local).get("acme/arm", "2.0.0")
    approvals = [approve(found, "maintainer", promote=True),
                 approve(review(submission(local / "acme/arm/2.0.0")), "maintainer",
                         promote=True)]
    index = public_index([arm, own], approvals, [], local_only={"mine"})
    text = json.dumps(index)
    assert [e["id"] + " " + e["release"] for e in index["components"]] == ["acme/arm 1.0.0"]
    entry = index["components"][0]
    assert entry["redistribution"] == "metadata-only"
    assert "solid" not in text and "<robot" not in text  # hashes, never bytes
    assert "file://" not in text and "/home/" not in text and "someone" not in text
    assert entry["origins"] == [{"url": "https://example.com/acme/arm.git", "commit": PIN}]
    assert index["disclaimer"] == DISCLAIMER
    assert public_index([arm], [approve(found, "maintainer")], [])["components"] == []


def test_badge_reproduces_from_lock_and_scenario(tmp_path):
    registry = tmp_path / "registry"
    arm_release(registry)
    evidence = tmp_path / "evidence"
    records = results(registry, evidence)
    cell = tmp_path / "cell"
    cell.mkdir()
    (cell / WORKCELL).write_text(json.dumps({"schema": "rdsa.workcell", "version": "1.0",
                                             "requires": {"acme/arm": "*"}}))
    Workcell(cell, Registry([DirectoryProvider("acme", registry)])).resolve()
    lock = json.loads((cell / LOCK).read_text())
    badge = matrix([component(registry)], records, evidence=evidence)["acme/arm"][0]
    locked = lock["packages"][0]
    assert badge.revision == locked["revision"]  # the result is for exactly the locked release
    assert (badge.scenario, badge.verifier, badge.version) == ("build-and-launch",
                                                               "rdsa-verify 1.0", "jazzy")
    # The same inputs give the same index, byte for byte.
    found = review(submission(registry / "acme/arm/1.0.0"))
    approvals = [approve(found, "maintainer", promote=True)]
    one = json.dumps(public_index([component(registry)], approvals, records, evidence=evidence))
    two = json.dumps(public_index([component(registry)], approvals, list(reversed(records)),
                                  evidence=evidence))
    assert one == two


def test_withdrawn_release_warns_and_keeps_pinned_projects(tmp_path):
    registry = tmp_path / "registry"
    for release in ("1.0.0", "1.1.0"):
        shutil.copytree(FIXTURE / "registry/acme/gripper" / release,
                        registry / "acme/gripper" / release)
        shutil.copytree(FIXTURE / "registry/acme/adapter" / release,
                        registry / "acme/adapter" / release)
    cell = tmp_path / "pinned"
    cell.mkdir()
    (cell / WORKCELL).write_text(json.dumps({"schema": "rdsa.workcell", "version": "1.0",
                                             "requires": {"acme/gripper": "^1.0"}}))
    Workcell(cell, Registry([DirectoryProvider("acme", registry)])).resolve()
    pinned = (cell / LOCK).read_text()
    withdraw(registry, "acme/gripper", "1.1.0", "finger collision mesh is wrong", "2026-12-30")

    again = Workcell(cell, Registry([DirectoryProvider("acme", registry)]))
    inventory = {i["id"]: i for i in again.restore()}
    assert inventory["acme/gripper"]["release"] == "1.1.0"  # the pinned project keeps it
    assert inventory["acme/gripper"]["withdrawn"]["reason"] == "finger collision mesh is wrong"
    plan = again.resolve(write=False)
    assert plan.lock["packages"][1]["release"] == "1.1.0"  # still pinned on re-resolve
    assert "COMPONENT_RELEASE_WITHDRAWN" in {d.code for d in plan.notes}
    assert (cell / LOCK).read_text() == pinned

    fresh = tmp_path / "new"
    fresh.mkdir()
    shutil.copy(cell / WORKCELL, fresh / WORKCELL)
    plan = Workcell(fresh, Registry([DirectoryProvider("acme", registry)])).resolve()
    assert {p["id"]: p["release"] for p in plan.lock["packages"]}["acme/gripper"] == "1.0.0"
    assert (registry / "acme/gripper/1.1.0/component.json").is_file()  # history kept
    gripper = DirectoryProvider("acme", registry).get("acme/gripper", "1.1.0")
    found = submission_like(gripper)
    index = public_index([gripper], [found], [], withdrawn={
        ("acme/gripper", "1.1.0"): {"reason": "finger collision mesh is wrong",
                                    "date": "2026-12-30"}})
    assert index["components"][0]["withdrawn"]["reason"] == "finger collision mesh is wrong"


def submission_like(component):
    from rdsa.components.compat import Approval

    return Approval(component.id, component.release, component.revision, "maintainer",
                    "bundle", promote=True)


def test_catalog_badges_and_server_filter(tmp_path, parts_catalog):
    TestClient = pytest.importorskip("fastapi.testclient").TestClient
    from rdsa.server import create_app

    provider = CatalogProvider(parts_catalog)
    ur5e = provider.get("catalog/ur5e", "unversioned")
    evidence = tmp_path / "evidence"
    records = [record_for(ur5e, "ros2-jazzy", "jazzy", "build-and-launch", "2026-12-30",
                          "rdsa-verify 1.0", "pass", evidence=evidence_file(
                              evidence, "ur5e.json", "{}"), base=evidence)]
    badges = catalog_badges(provider, records, evidence=evidence)
    assert list(badges) == ["ur5e"]  # untested parts get no badge at all
    client = TestClient(create_app(parts_catalog, compatibility=badges))
    found = client.post("/api/robots/filter", json={"verified_on": "ros2-jazzy"}).json()
    assert [p["id"] for p in found] == ["ur5e"]
    assert found[0]["compatibility"][0]["status"] == "pass"
    every = client.post("/api/robots/filter", json={"type": "arm"}).json()
    assert "compatibility" not in next(p for p in every if p["id"] == "ur3e")
    assert client.post("/api/robots/filter", json={"verified_on": "mujoco"}).json() == []


def test_profiles_match_the_web_page():
    text = (ROOT / "frontend/src/compat.ts").read_text()
    assert re.findall(r'id: "([\w-]+)"', text) == [p.id for p in DEFAULT_PROFILES]
    assert DISCLAIMER in text
