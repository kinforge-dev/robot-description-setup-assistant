"""get_disclosure_policy and revoke_disclosure (#319).

An operation of every interface (#467); rdsa.mcp.tools still names it."""
from __future__ import annotations

import logging

from pydantic import Field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.operations import (
    Envelope,
    Model,
    Operation,
    register,
    short,
)
from rdsa.operations.session import Context

log = logging.getLogger("rdsa.mcp")
Tool = Operation


# get_disclosure_policy and revoke_disclosure (#319) ---------------------------------------------

class PolicyInput(Model):
    pass


class DisclosureState(Model):
    levels: dict[str, str]
    choices: dict[str, list[str]]
    private_terms: int  # how many the operator named; never the terms themselves
    redactions: int
    grants: list[str]
    revoked: list[str]
    network: str
    execution: str
    runners: list[str]
    account_required: bool
    telemetry: bool
    external_endpoints: list[str]
    boundaries: dict[str, str]


def get_disclosure_policy(context: Context, _args: PolicyInput) -> Envelope:
    state = DisclosureState.model_validate(context.privacy.state())
    shown = ", ".join(f"{k} {v}" for k, v in state.levels.items())
    return Envelope[DisclosureState](status="ok", summary=short(
        f"replies hold: {shown}; network {state.network}; no account, no telemetry"),
        result=state)


class RevokeInput(Model):
    category: str | None = Field(default=None, description="Narrow this category for the rest "
                                 "of the session, such as label")
    level: str | None = Field(default=None, description="The narrower level, such as opaque "
                              "or withhold; get_disclosure_policy lists the choices")
    grant: str | None = Field(default=None, description="Or drop this grant, as "
                              "operation:category:destination")


def revoke_disclosure(context: Context, args: RevokeInput) -> Envelope:

    if args.grant:
        try:
            dropped = context.privacy.revoke_grant(args.grant)
        except ValueError as error:
            raise DiagnosticError([Diagnostic(code="ARGUMENT_INVALID", path="grant",
                                              message=str(error)[:300])]) from None
        what = f"grant {args.grant} " + ("dropped" if dropped else "was not held")
    elif args.category and args.level:
        context.privacy.revoke(args.category, args.level)
        what = f"{args.category} is {args.level} until this server stops"
    else:
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_INVALID", path="category", message="give category and level, or "
            "grant", next_action="get_disclosure_policy lists both.")])
    state = DisclosureState.model_validate(context.privacy.state())
    return Envelope[DisclosureState](status="ok", summary=short(what), result=state)


register(Tool(
    name="get_disclosure_policy", title="What replies may hold",
    description="The data categories (path, label, source_text, render, diagnostic, log, "
    "artifact_body) and how much of each a reply holds, the grants for sending data anywhere "
    "else, the network and runner settings, and the data boundaries. RDSA needs no account and "
    "sends no telemetry. Only the user sets wider levels, when starting the server.",
    input=PolicyInput, output=DisclosureState, run=get_disclosure_policy))
register(Tool(
    name="revoke_disclosure", title="Narrow what replies hold",
    description="Narrow one category, such as label to opaque, or drop one grant, for the rest "
    "of this session. A wider level is refused (DISCLOSURE_WIDEN_REFUSED): only the user can "
    "widen it by restarting rdsa-mcp. Nothing is stored; a restart starts from the flags given.",
    input=RevokeInput, output=DisclosureState, run=revoke_disclosure))
