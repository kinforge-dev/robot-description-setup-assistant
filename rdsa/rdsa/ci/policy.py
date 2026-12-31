"""The policy file (rdsa-ci.yaml, version 1) and the approved baseline (#315).

The policy names the models, what each must pass and what fails the job. It holds no commands:
nothing in it is run. The baseline is the reviewed state of each model: a copy of its URDF, the
sha256 of each mesh it names, its input digest, the findings accepted as known debt with a
reason, and the runtime profiles that passed on exactly those inputs. Only `rdsa-ci accept`
writes it, and a change to it is reviewed like code.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
BASELINE_FILE = "baseline.json"


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)


class ModelPolicy(Model):
    name: str = Field(description="lower_snake_case, unique; names its baseline")
    path: str = Field(default=".", description="What Doctor reads, relative to the repository: "
                      "a folder that holds the model's packages, a .urdf or a .zip")
    entry: str = Field(description="The URDF, relative to path")
    target: str | None = Field(default=None, description="Also check what this target needs")
    profiles: tuple[str, ...] = Field(default=(), description="Execution profiles this model "
                                      "must pass, such as mujoco. Run only in trusted mode")
    frames: tuple[str, ...] | None = Field(default=None, description="Frames whose pose to "
                                           "compare with the baseline; default the leaf links")
    relative_to: str | None = Field(default=None, description="Also compare relative to this")
    poses: dict[str, dict[str, float]] = Field(
        default_factory=dict, description="Named joint vectors, rad or m, at which poses are "
        "compared; zero is always compared")

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not NAME.fullmatch(value):
            raise ValueError("a model name is lower_snake_case")
        return value

    @field_validator("entry")
    @classmethod
    def _entry(cls, value: str) -> str:
        if not value.endswith(".urdf"):
            raise ValueError("the entry is a .urdf: xacro is never expanded in CI")
        return value


class Tolerances(Model):
    position_m: float = Field(default=1e-6, ge=0)
    angle_rad: float = Field(default=1e-6, ge=0)


class FailOn(Model):
    changes: bool = Field(default=True, description="A mechanical change against the baseline "
                          "fails until the baseline is updated in a reviewed change")
    warnings: bool = Field(default=False, description="A warning that is not accepted fails")


class Policy(Model):
    version: Literal[1]
    baseline: str = Field(default=".rdsa/baseline", description="Folder of the baseline, "
                          "relative to the repository")
    models: tuple[ModelPolicy, ...] = Field(min_length=1)
    tolerances: Tolerances = Tolerances()
    fail_on: FailOn = FailOn()


class Accepted(Model):
    code: str
    severity: str
    entity: str | None = None
    reason: str = Field(min_length=1)


class ModelBaseline(Model):
    urdf: str = Field(description="File name of the URDF copy in the baseline folder")
    urdf_sha256: str
    meshes: dict[str, str | None] = Field(description="Mesh address -> sha256, None if unread")
    input_digest: str
    accepted: dict[str, Accepted] = Field(default_factory=dict, description="Finding id -> why")
    profiles: dict[str, str] = Field(default_factory=dict, description="Profile -> pass, "
                                     "on exactly input_digest")


class Baseline(Model):
    version: Literal[1] = 1
    policy_sha256: str = Field(description="Of the policy file it was accepted under")
    models: dict[str, ModelBaseline] = Field(default_factory=dict)


def _invalid(code: str, message: str, **fields: object) -> DiagnosticError:
    return DiagnosticError([Diagnostic(code=code, message=message, category="input",
                                       **fields)])  # type: ignore[arg-type]


def parse_policy(text: str, where: str = "rdsa-ci.yaml") -> Policy:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise _invalid("CI_POLICY_INVALID", f"the policy is not YAML: {error}",
                       path=where) from None
    try:
        policy = Policy.model_validate(data)
    except ValidationError as error:
        first = error.errors()[0]
        raise _invalid("CI_POLICY_INVALID", f"the policy is invalid: {first['msg']}",
                       path=where, entity=".".join(str(p) for p in first["loc"]),
                       next_action="Correct the policy; docs/ci.md lists its fields.") from None
    names = [m.name for m in policy.models]
    if len(set(names)) != len(names):
        raise _invalid("CI_POLICY_INVALID", "two models have the same name", path=where)
    return policy


def load_policy(path: Path) -> Policy:
    try:
        return parse_policy(path.read_text(), str(path))
    except OSError as error:
        raise _invalid("CI_POLICY_MISSING", f"the policy cannot be read: {error.strerror}",
                       path=str(path), next_action="Add rdsa-ci.yaml or pass --policy.") from None


def parse_baseline(text: str, where: str) -> Baseline:
    try:
        return Baseline.model_validate_json(text)
    except ValidationError as error:
        raise _invalid("CI_BASELINE_INVALID", f"the baseline is invalid: "
                       f"{error.errors()[0]['msg']}", path=where,
                       next_action="Write it again with rdsa-ci accept.") from None
