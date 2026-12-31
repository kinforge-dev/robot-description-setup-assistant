"""A project's datasheet review, kept as append-only evidence records (#306 on #294).

Each review event (a document version, a proposal, a decision) is one evidence record of kind
``rdsa.datasheet-review``, so the review travels in the project's archive, superseded and
rejected values stay on record, and nothing is ever rewritten. Applying approvals to a component
is an ordinary project edit: a new revision, checked against the revision the caller read.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..contracts.diagnostics import Diagnostic
from ..project.store import ProjectStore, Saved
from .review import Applied, DatasheetError, Event, Review, apply, load

KIND = "rdsa.datasheet-review"


class ProjectReview:
    """The review of one project. Every change goes through ``change`` so that a decision made
    on a review that moved on in another process is refused, not interleaved."""

    def __init__(self, store: ProjectStore, name: str) -> None:
        self.store = store
        self.name = name

    def load(self) -> Review:
        records, _ = self.store.evidence(self.name)
        return load([{k: v for k, v in r.items() if k not in ("kind", "sequence")}
                     for r in records if r.get("kind") == KIND])

    def change(self, operation: Callable[[Review], Any]) -> tuple[Review, Any]:
        """Run operation on the current review and record the events it added. operation
        returns the new Review, or a tuple whose first item is it."""
        before = self.load()
        result = operation(before)
        after = result[0] if isinstance(result, tuple) else result
        if not isinstance(after, Review) or after.events[:before.sequence] != before.events:
            raise DatasheetError("DATASHEET_INVALID", "an operation may only add events")
        if self.load().sequence != before.sequence:
            raise DatasheetError("DATASHEET_REVIEW_STALE", "the review changed while this "
                                 "operation ran", next_action="Run it again.")
        for event in after.events[before.sequence:]:
            self.store.append_evidence(self.name, {"kind": KIND} | event.dump())
        return after, result

    def apply(self, component: str, base: int, message: str = ""
              ) -> tuple[Saved, Applied]:
        """Write the approved values into the project's component as a new revision."""
        head = self.store.open(self.name).head
        definition = head.components.get(component)
        if definition is None:
            raise DatasheetError("DATASHEET_UNKNOWN_ENTITY", "the project has no such "
                                 "component", entity=component)
        applied = apply(definition, self.load())
        saved = self.store.save(self.name, base, components=[applied.definition],
                                message=message or f"datasheet values for {component}")
        return saved, applied


def events(records: list[dict[str, Any]]) -> list[Event]:
    return list(load([{k: v for k, v in r.items() if k not in ("kind", "sequence")}
                      for r in records if r.get("kind") == KIND]).events)


__all__ = ["KIND", "Diagnostic", "ProjectReview", "events"]
