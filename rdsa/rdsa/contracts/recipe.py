"""A recipe: one job of RDSA written down, to run again without the chat that made it (#264).

A recipe holds what an agent asked the MCP tools for, as plain data: the AssemblySpec, the load
the user named, the export and the verification level. It holds no handle, because a handle
belongs to one process. Every number carries its unit in its key (``translation_m``,
``rpy_rad``, ``payload_kg``), as in the AssemblySpec.

``sources`` is the source manifest: what the model was made from the last time, written by
``rdsa replay --save``. A replay compares what it finds now with it and stops with
REPLAY_SOURCES_CHANGED on any difference, unless it is told to ``refresh``: a recipe never
gives another model silently.

``draft`` (1.1, #421) records the RobotDefinition draft steps that made the recipe's own
components: create_draft, draft_generate, edit_draft and finalize_draft, with the arguments they
were called with and the revision each left. A replay runs them first in its output folder, stops
with REPLAY_DRAFT_DIVERGED when a step leaves another revision, and gives each finalized component
to the spec where an instance's source is ``{kind: draft, component: <id>}``. A handle never goes
into a recipe.

Version policy as for the spec: a reader takes every 1.x and refuses another major version.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .diagnostics import Diagnostic

SCHEMA = "rdsa.recipe"
VERSION = "1.1"
MAJOR = 1


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class ExportStep(Part):
    target: str = Field(description="Target id, such as ros2_description")
    options: dict[str, Any] = Field(default_factory=dict, description="The target's options")
    output_name: str | None = Field(
        default=None, description="Folder under the output folder; it must not exist yet")
    strict: bool = True
    allow_approximations: list[str] = Field(default_factory=list)


class VerifyStep(Part):
    level: str = Field(description="generated, static, build or runtime")
    allow_network: bool = False


DRAFT_TOOLS = ("create_draft", "draft_generate", "edit_draft", "finalize_draft")


class DraftStep(Part):
    tool: Literal["create_draft", "draft_generate", "edit_draft", "finalize_draft"]
    arguments: dict[str, Any] = Field(
        description="The tool's arguments as they were called, expected_revision included")
    revision: int | None = Field(
        default=None, ge=1, description="The draft revision the step left when it was recorded; "
        "a replay that gets another stops with REPLAY_DRAFT_DIVERGED. None: not compared")


class Sources(Part):
    """What a model was made from: the parts' packages at their commits, and its digests."""

    catalog_revision: str | None = None
    model_revision: str | None = None
    urdf_sha256: str | None = None
    assets_sha256: str | None = None
    packages: dict[str, str | None] = Field(
        default_factory=dict, description="Package to the commit it was read at; None: unknown")


class Recipe(Part):
    schema_: Literal["rdsa.recipe"] = Field(default="rdsa.recipe", alias="schema")
    version: str = Field(default=VERSION, pattern=r"^1\.\d+$")
    name: str | None = None
    spec: dict[str, Any] = Field(description="AssemblySpec 1.x")
    payload_kg: float | None = Field(default=None, ge=0)
    payload_meaning: Literal["unspecified", "rated_payload", "workpiece_mass"] = "unspecified"
    export: ExportStep | None = None
    verify: VerifyStep | None = None
    sources: Sources | None = Field(default=None, description="Written by rdsa replay --save")
    draft: list[DraftStep] | None = Field(
        default=None, description="1.1: draft steps run before the spec is resolved; an "
        "instance source {kind: draft, component: <id>} takes the component they finalize")

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False,
                              populate_by_name=True)


def differences(expected: Sources, observed: Sources) -> list[Diagnostic]:
    """REPLAY_SOURCES_CHANGED for each value a replay found other than the recipe recorded.
    A value the recipe left out is not compared."""
    found = []
    for key in ("catalog_revision", "model_revision", "urdf_sha256", "assets_sha256"):
        want, have = getattr(expected, key), getattr(observed, key)
        if want is not None and want != have:
            found.append(_changed(key, key, want, have))
    for package, commit in sorted(expected.packages.items()):
        have = observed.packages.get(package)
        if commit != have:
            found.append(_changed(f"packages.{package}", package, commit, have))
    return found


def _changed(path: str, entity: str, expected: Any, observed: Any) -> Diagnostic:
    return Diagnostic(
        code="REPLAY_SOURCES_CHANGED", path=f"sources.{path}", entity=entity,
        expected=expected, observed=observed,
        message=f"{entity} is not what the recipe was recorded with",
        next_action="Review the change; replay with refresh to accept it and save the new "
                    "sources.")


def finalized(steps: list[DraftStep]) -> list[str]:
    """The components the draft steps finalize, in order."""
    return [str(s.arguments.get("component")) for s in steps if s.tool == "finalize_draft"]


def drafted_components(spec: Any) -> list[tuple[int, str]]:
    """(instance index, component) for each instance whose source is a draft component."""
    found = []
    for i, instance in enumerate((spec or {}).get("instances") or []):
        source = instance.get("source") if isinstance(instance, dict) else None
        if isinstance(source, dict) and source.get("kind") == "draft":
            found.append((i, str(source.get("component"))))
    return found


def with_handles(spec: dict[str, Any], handles: dict[str, str]) -> dict[str, Any]:
    """The spec with each draft source replaced by the local handle of its component."""
    instances = []
    for instance in spec.get("instances") or []:
        source = instance.get("source") if isinstance(instance, dict) else None
        if isinstance(source, dict) and source.get("kind") == "draft":
            instance = {**instance, "source": {"kind": "local",
                                               "handle": handles[str(source["component"])]}}
        instances.append(instance)
    return {**spec, "instances": instances}
