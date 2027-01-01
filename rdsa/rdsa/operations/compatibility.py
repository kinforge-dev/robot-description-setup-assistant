"""check_export (#470): what export_model and verify_artifact would do with a model, before
anything is written.

It is rdsa.targets.Registry.compatibility on a resolved model: the source the target can be
written from, the options, each feature, whether the target can export here and, for each
verification level, whether its runtime is here and whether the operator's flags allow it. Its
arguments cannot grant anything: the permission comes from how rdsa-mcp was started.
"""
from __future__ import annotations

from typing import Any

from pydantic import Field

from rdsa.operations import Envelope, Model, register, short
from rdsa.operations import Operation as Tool
from rdsa.operations.session import Context


class CheckInput(Model):
    model: str = Field(description="Handle from resolve_assembly")
    target: str = Field(description="Target id from get_capabilities")
    options: dict[str, Any] = Field(default_factory=dict, description="As for export_model")
    strict: bool = Field(default=True, description="As for export_model")
    allow_approximations: list[str] = Field(default_factory=list,
                                            description="As for export_model")


class LevelOut(Model):
    level: str
    available: bool = Field(description="Its runtime is here")
    permitted: bool = Field(description="The operator's flags allow it here")
    network: bool = Field(description="It fetches the pinned sources, or reads an offline "
                          "bundle")
    missing: list[dict[str, Any]] = Field(description="What the runtime lacks")
    refused: list[dict[str, Any]] = Field(description="Why the operator's policy refuses it")


class CheckOut(Model):
    target: str
    source: str = Field(description="What the model is made of: catalog, imported, authored "
                        "or mixed")
    exportable: bool = Field(description="Nothing in the request stops export_model; whether "
                             "the target's runtime is here is export.available")
    model_revision: str | None
    blocked: list[dict[str, Any]] = Field(description="Why export_model would refuse it, in "
                                          "the order it reports them")
    losses: list[dict[str, Any]] = Field(description="Each feature that is not preserved")
    export: dict[str, Any] = Field(description="Whether the target can export here")
    verify: list[LevelOut] | None = Field(description="None: the target has no verifier")
    writable: bool = Field(description="An output folder was given, so export_model may write")
    next_actions: list[str]


def check_export(context: Context, args: CheckInput) -> Envelope:
    from rdsa.service.artifacts import NETWORK_LEVELS
    from rdsa.service.mixed import source_kind

    resolution = context.resolution(args.model)
    service = context.service_for(resolution.spec)
    registry = service.targets
    offline = context.offline is not None

    def authorize(level: str) -> Any:
        # As verify_artifact checks it, with the network asked for where the level needs it
        # and no offline bundle stands in: the request cannot grant it, the flags do.
        return context.privacy.authorize_verification(
            level, level in NETWORK_LEVELS and not offline, NETWORK_LEVELS)

    found = registry.compatibility(
        resolution.model, args.target, source=source_kind(service, resolution.spec),
        options=args.options, strict=args.strict, allow=tuple(args.allow_approximations),
        probe=True, authorize=authorize)
    levels = None if found.verify is None else [LevelOut(
        level=r.level, available=r.available, permitted=r.permitted, network=r.network,
        missing=[d.model_dump(mode="json", exclude_none=True) for d in r.missing],
        refused=[d.model_dump(mode="json", exclude_none=True) for d in r.refused])
        for r in found.verify]
    result = CheckOut(
        target=found.target, source=found.source, exportable=found.exportable,
        model_revision=resolution.model.identity.model_revision,
        blocked=[d.model_dump(mode="json", exclude_none=True) for d in found.blocked],
        losses=[loss.model_dump(mode="json", exclude_defaults=True) for loss in found.losses
                if loss.kind != "preserved"],
        export=found.export.model_dump(mode="json") if found.export else {},
        verify=levels, writable=context.outputs is not None,
        next_actions=list(found.next_actions))
    ready = [r.level for r in found.verify or () if r.available and r.permitted]
    summary = (f"{found.target} from a {found.source} model: "
               + ("exportable" if found.exportable else f"refused ({found.blocked[0].code})")
               + ("" if found.export is None or found.export.available
                  else ", but its runtime is not here")
               + (f"; verifiable here at {', '.join(ready)}" if ready else
                  "; no verification level runs here" if found.verify is not None else
                  "; it has no verifier"))
    return Envelope[CheckOut](status="ok", summary=short(summary), result=result)


register(Tool(
    name="check_export", title="Check an export before writing it",
    description="Read-only: what export_model would do with a resolved model and a target, and "
    "what verify_artifact could do here, without writing or starting anything. Says whether "
    "the target can be written from what the model is made of (catalog, imported, authored or "
    "mixed parts), whether the options are the target's, which features it cannot hold or "
    "approximates (approximations still need allow_approximations by name), whether its "
    "runtime is here, and for each verification level whether its runtime is here and whether "
    "the operator allows it. Arguments cannot grant a level: the server's flags do.",
    input=CheckInput, output=CheckOut, run=check_export))
