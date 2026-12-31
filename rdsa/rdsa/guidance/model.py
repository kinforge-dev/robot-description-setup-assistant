"""The shapes of the guidance index (#325): entries, examples, pages.

An entry is one thing an agent may need to look up: a diagnostic code, a question RDSA asks, a
model feature and what each target does with it, a target, an execution profile, a named frame
or a reviewed example. Every entry says where its content comes from (curated: reviewed text
shipped in rdsa.guidance; declared: read from the registries of this installation) and whether
it is available here, and why not.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Contract, Diagnostic

SCHEMA: Literal["rdsa.guidance/1"] = "rdsa.guidance/1"
Kind = Literal["diagnostic", "question", "feature", "target", "profile", "frame", "example"]
KINDS: tuple[str, ...] = ("diagnostic", "question", "feature", "target", "profile", "frame",
                          "example")
Source = Literal["curated", "declared"]


class Requires(Contract):
    """What an entry or example needs of this installation."""

    tools: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()
    profiles: tuple[str, ...] = ()
    # Python distribution -> version range, such as {"mujoco": ">=4.2,<5"}
    runtimes: dict[str, str] = Field(default_factory=dict)
    gpu: bool = Field(default=False, description="Needs a GPU. RDSA detects none, so an entry "
                      "that needs one is never available and never claims to have run")


class NextCall(Contract):
    """A call an agent can make next. arguments are complete except the fields in fill, which
    the agent takes from an earlier answer or from the user; sample holds values of the right
    type for them, used only to check the call against the tool's schema."""

    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    fill: dict[str, str] = Field(default_factory=dict, description="Field -> where it comes from")
    sample: dict[str, Any] = Field(default_factory=dict)
    why: str


class Availability(Contract):
    status: Literal["available", "unavailable"]
    reasons: tuple[Diagnostic, ...] = ()


class Support(Contract):
    """What one target does with one feature."""

    target: str
    support: str  # preserved, mapped, approximated, unsupported, unchecked
    note: str | None = None


class Entry(Contract):
    id: str = Field(description="Stable: <kind>:<name>, such as diagnostic:MESH_MISSING")
    kind: Kind
    version: int = Field(ge=1, description="Of the curated text; a new meaning, a new version")
    title: str
    summary: str
    category: str | None = None
    severity: str | None = None
    units: tuple[str, ...] = ()
    recovery: tuple[str, ...] = ()
    next_calls: tuple[NextCall, ...] = ()
    verify: tuple[str, ...] = Field(default=(), description="Commands that show it is fixed")
    losses: tuple[Support, ...] = Field(default=(), description="Of a feature, per target")
    related: tuple[str, ...] = ()
    examples: tuple[str, ...] = ()
    emitted_by: tuple[str, ...] = Field(default=(), description="Modules of rdsa that report it")
    applies: Requires = Requires()
    facts: dict[str, Any] = Field(default_factory=dict, description="Declared values, such as "
                                  "a target's version and verification levels")
    source: Source = "curated"
    source_revision: str = ""
    availability: Availability = Availability(status="available")


class Expect(Contract):
    status: str
    codes: tuple[str, ...] = ()
    needs_field: str | None = None


class Example(Contract):
    """A reviewed call with the answer it must give. input_root is a folder of the repository
    that the example reads; installed without the repository, the example is still a valid
    call, but only CI runs it."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    version: int = Field(ge=1)
    title: str
    tool: str
    arguments: dict[str, Any]
    input_root: str | None = None
    expect: Expect
    shows: tuple[str, ...] = Field(default=(), description="Entry ids it is an example of")
    requires: Requires = Requires()
    schema_digest: str = Field(description="Of the tool's input schema when it was reviewed")
    # A route of several calls: what follows the reviewed call, as NextCall mappings (#484).
    # Each is checked against its tool's schema like any suggested call, but only the first
    # call is run by CI.
    then: tuple[dict[str, Any], ...] = ()
    summary: str | None = Field(default=None, description="What the route is for, in the words "
                                "a user would search with; default: the expected answer")


class Card(Contract):
    """An entry in a list: enough to choose which one to read."""

    id: str
    kind: Kind
    title: str
    status: Literal["available", "unavailable"]


class Page(Contract):
    schema_: Literal["rdsa.guidance/1"] = Field(default=SCHEMA, alias="schema")
    revision: str = Field(description="Of the whole index here; a cursor is valid for it only")
    total: int
    entries: tuple[Card, ...]
    next_cursor: str | None = None
