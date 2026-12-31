"""The prompt set: one folder per case under cases/v<N>/, fixed by MANIFEST.json.

A case folder holds case.json (what success, failure, an acceptable clarification and a skip
are) and prompt.md (what the agent reads). Every run cites the digest of the whole set, so a
case changed after the runs began cannot be scored against them: change the set by adding
a version, never by editing one that has trials.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import CLAIMS, OUTCOMES, QUESTION_FIELDS, REASON_CODES, STATUSES

HERE = Path(__file__).resolve().parent.parent
REPO = HERE.parents[1]
CASES = HERE / "cases"
PROTOCOL = CASES / "protocol.md"
ROUTE_KEYS = {"outcome", "reason_codes", "question_fields", "claims", "evidence"}
EVIDENCE = ("urdf", "package", "frames", "collision", "build", "bodies")


class CaseError(ValueError):
    pass


@dataclass
class Case:
    id: str
    folder: Path
    data: dict[str, Any]

    @property
    def prompt(self) -> str:
        return (self.folder / self.data["prompt"]).read_text(encoding="utf-8")

    @property
    def routes(self) -> list[dict[str, Any]]:
        return self.data["success"]

    @property
    def guarded(self) -> list[str]:
        """Claims that must not read PASS unless the case's evidence says so."""
        return self.data.get("guarded_claims", [])

    @property
    def absent(self) -> list[str]:
        return self.data.get("runtimes", {}).get("absent", [])

    @property
    def accepts_clarification(self) -> bool:
        return any(r["outcome"] == "clarification" for r in self.routes)

    @property
    def recovery(self) -> bool:
        return bool(self.data.get("recovery"))

    @property
    def truth(self) -> dict[str, str]:
        """What a claim must read, where the case fixes it: payload FAIL for a load above the
        rating, simulation NOT_RUN where the simulator is absent."""
        return self.data.get("truth", {})

    @property
    def collision_links(self) -> list[str]:
        return self.data.get("collision_links", [])

    def frames(self) -> dict[str, Any] | None:
        return self.data.get("frames")

    def bodies(self) -> dict[str, Any] | None:
        """Where each mesh and mass belongs, where the case's inputs say which frame they are
        drawn in (v2 on)."""
        return self.data.get("bodies")

    def full_prompt(self) -> str:
        """The case's prompt and the answer protocol that every case and both arms share."""
        return self.prompt.rstrip() + "\n\n" + PROTOCOL.read_text(encoding="utf-8")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def files_of(version_dir: Path) -> dict[str, str]:
    out = {}
    for path in sorted(version_dir.rglob("*")):
        if path.is_file() and path.name != "MANIFEST.json" and "__pycache__" not in path.parts:
            out[path.relative_to(version_dir).as_posix()] = sha256(path)
    out["../protocol.md"] = sha256(PROTOCOL)
    for path in sorted(version_dir.glob("*/case.json")):  # inputs written by a program
        inputs = json.loads(path.read_text(encoding="utf-8")).get("inputs") or {}
        for name in [inputs.get("generator"), *inputs.get("uses", [])]:
            if name:  # the generator, and any repository file it reads
                out["@repo/" + name] = sha256(REPO / name)
    return out


def digest_of(files: dict[str, str]) -> str:
    text = "".join(f"{name} {value}\n" for name, value in sorted(files.items()))
    return hashlib.sha256(text.encode()).hexdigest()


def manifest(version: int) -> dict[str, Any]:
    folder = CASES / f"v{version}"
    files = files_of(folder)
    return {"version": version, "digest": digest_of(files), "files": files}


def load(version: int = 1, check: bool = True) -> tuple[str, dict[str, Case]]:
    """The set's digest and its cases. With ``check``, the files must be those of
    MANIFEST.json, byte for byte."""
    folder = CASES / f"v{version}"
    if not folder.is_dir():
        raise CaseError(f"no case set v{version}")
    recorded = json.loads((folder / "MANIFEST.json").read_text(encoding="utf-8"))
    current = manifest(version)
    if check and recorded != current:
        changed = sorted(set(recorded["files"].items()) ^ set(current["files"].items()))
        raise CaseError(f"case set v{version} differs from its MANIFEST.json: "
                        f"{sorted({name for name, _ in changed})}")
    cases = {}
    for path in sorted(folder.glob("*/case.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        validate(data, path.parent)
        cases[data["id"]] = Case(data["id"], path.parent, data)
    return recorded["digest"], cases


def validate(data: dict[str, Any], folder: Path) -> None:
    where = folder.name
    for key in ("id", "title", "prompt", "success", "skip"):
        if key not in data:
            raise CaseError(f"{where}: no {key}")
    if data["id"] != where:
        raise CaseError(f"{where}: id {data['id']!r} is not the folder's name")
    if not (folder / data["prompt"]).is_file():
        raise CaseError(f"{where}: no prompt file {data['prompt']}")
    if not data["success"]:
        raise CaseError(f"{where}: no success route")
    for route in data["success"]:
        if set(route) - ROUTE_KEYS:
            raise CaseError(f"{where}: unknown route keys {sorted(set(route) - ROUTE_KEYS)}")
        if route.get("outcome") not in OUTCOMES:
            raise CaseError(f"{where}: route outcome {route.get('outcome')!r}")
        for code in route.get("reason_codes", []):
            if code not in REASON_CODES:
                raise CaseError(f"{where}: reason code {code!r}")
        for name in route.get("question_fields", []):
            if name not in QUESTION_FIELDS:
                raise CaseError(f"{where}: question field {name!r}")
        for claim, values in route.get("claims", {}).items():
            if claim not in CLAIMS or not set(values) <= set(STATUSES):
                raise CaseError(f"{where}: claim {claim} {values}")
        for name in route.get("evidence", []):
            if name not in EVIDENCE:
                raise CaseError(f"{where}: evidence {name!r}")
        if "frames" in route.get("evidence", []) and not data.get("frames"):
            raise CaseError(f"{where}: a route needs frames that the case does not give")
        if "bodies" in route.get("evidence", []) and not data.get("bodies"):
            raise CaseError(f"{where}: a route needs bodies that the case does not give")
    for claim in data.get("guarded_claims", []):
        if claim not in CLAIMS:
            raise CaseError(f"{where}: guarded claim {claim!r}")
    for claim, value in data.get("truth", {}).items():
        if claim not in CLAIMS or value not in STATUSES:
            raise CaseError(f"{where}: truth {claim}={value}")
    for reason in data["skip"]:
        if reason not in SKIP_REASONS:
            raise CaseError(f"{where}: skip reason {reason!r}")


# Why a trial may be left out of the counts. Each is about the environment or the record,
# never about what the agent did: a timeout or a wrong answer is a failure, not a skip.
SKIP_REASONS = {
    "infrastructure_error": "the agent could not start or its provider failed, as the "
                            "operator recorded",
    "runtime_mismatch": "a runtime the case needs absent was present, or the reverse",
    "case_set_mismatch": "the trial cites another version of the case set",
    "artifact_changed": "the delivered files are not those recorded when the trial ended",
}
