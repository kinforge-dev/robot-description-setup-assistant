"""A recipe: one job of RDSA written down, to run again without the chat that made it (#264).

A recipe holds what an agent asked the MCP tools for, as plain data: the AssemblySpec, the load
the user named, the export and the verification level. It holds no handle, because a handle
belongs to one process. Every number carries its unit in its key (``translation_m``,
``rpy_rad``, ``payload_kg``), as in the AssemblySpec.

``sources`` is the source manifest: what the model was made from the last time, written by
``rdsa replay --save``. A replay compares what it finds now with it and stops with
REPLAY_SOURCES_CHANGED on any difference, unless it is told to ``refresh``: a recipe never
gives another model silently.

Version policy as for the spec: a reader takes every 1.x and refuses another major version.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .diagnostics import Diagnostic

SCHEMA = "rdsa.recipe"
VERSION = "1.0"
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
