"""Several exports of one approved robot (#474): one plan that resolves the model once, checks
every target before anything is written, exports each with the same model and verifies each at
the levels asked for. Built on the workflow plan (rdsa.workflow), so it pauses, resumes and
takes up published work the same way. The single-target export_model stays as it is.

Each target is a group of steps, ``check_<id>``, ``export_<id>`` and ``verify_<id>_<level>``,
after the ``resolve`` step. With the policy ``all``, nothing is exported until every target's
check passes. With ``subset``, a target that is refused or fails is dropped with its reasons and
the others go on. See docs/workflows.md.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import Field

from rdsa.workflow import Part, Policy, WorkflowPlan, WorkflowStep

_ID = r"^[a-z][a-z0-9_]{0,30}$"


class TargetRequest(Part):
    target: str = Field(description="Target id, such as ros2_description")
    id: str | None = Field(default=None, pattern=_ID, description="The group's name in the "
                           "plan; the target id when only one request has that target")
    options: dict[str, Any] = Field(default_factory=dict)
    output_name: str | None = Field(default=None, description="Under the output folder; "
                                    "default <plan>-<id>. It must be free, or this plan's own")
    strict: bool = True
    allow_approximations: list[str] = Field(default_factory=list, description="Losses the "
                                            "user agreed to")
    verify: list[str] = Field(default_factory=list, description="Levels to verify at, such as "
                              "generated, static. One that cannot run here is not run, and "
                              "never counts as passed")
    allow_network: bool = False


def _group(request: TargetRequest) -> str:
    return request.id or re.sub(r"[^a-z0-9_]", "_", request.target.lower())


def exports_plan(name: str, resolve: Mapping[str, Any], targets: Iterable[TargetRequest |
                                                                          Mapping[str, Any]],
                 policy: Policy = "all", before: Iterable[WorkflowStep | Mapping[str, Any]] = ()
                 ) -> WorkflowPlan:
    """The plan: the steps before (authoring, approval), one resolve_assembly with these
    arguments, then each target's check, export and verification. Every export expects the
    model revision the resolve step gave, so no artifact comes from another model."""
    requests = [t if isinstance(t, TargetRequest) else TargetRequest.model_validate(t)
                for t in targets]
    steps = [s if isinstance(s, WorkflowStep) else WorkflowStep.model_validate(s)
             for s in before]
    steps.append(WorkflowStep(id="resolve", operation="resolve_assembly",
                              arguments=dict(resolve)))
    model = {"$from": "resolve.handle"}
    revision = {"$from": "resolve.model_revision"}
    shared = lambda r: {"options": r.options, "strict": r.strict,  # noqa: E731
                        "allow_approximations": r.allow_approximations}
    for request in requests:  # every check first: nothing is written before they all ran
        group = _group(request)
        steps.append(WorkflowStep(id=f"check_{group}", operation="check_export", group=group,
                                  arguments={"model": model, "target": request.target,
                                             **shared(request)}))
    for request in requests:
        group = _group(request)
        steps.append(WorkflowStep(
            id=f"export_{group}", operation="export_model", group=group,
            after=[f"check_{group}"], expect={"model_revision": revision},
            arguments={"model": model, "expected_revision": revision, "target": request.target,
                       "output_name": request.output_name or f"{name}-{group}",
                       **shared(request)}))
        for level in request.verify:
            steps.append(WorkflowStep(
                id=f"verify_{group}_{re.sub(r'[^a-z0-9_]', '_', level)}",
                operation="verify_artifact", group=group,
                arguments={"artifact": {"$from": f"export_{group}.artifact"}, "level": level,
                           "allow_network": request.allow_network}))
    return WorkflowPlan(name=name, steps=steps, policy=policy)
