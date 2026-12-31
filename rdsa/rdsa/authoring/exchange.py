"""A change file from the Robot Designer, applied to a draft (#304).

The browser opens a draft as a project ZIP (``rdsa.project.archive.export_archive``), the engineer
edits it, and the page writes a change file. The file is an ``edit_draft`` request and nothing
more: the draft's project id, the component, the revision the ZIP was exported at, edits by entity
path, an idempotency key and the questions it answers. It carries no file bytes and no script.

Applying it is ``drafts.edit`` with ``expected_revision`` from the file, so a change made on an
older revision than the head is refused with ``PROJECT_REVISION_CONFLICT`` and nothing is written;
the same file twice gives the first revision again.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rdsa.authoring import drafts
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

SCHEMA = "rdsa.draft-change"
MAJOR = 1
MAX_BYTES = 4 * 1024 * 1024
MAX_EDITS = 200
FIELDS = {"schema", "version", "project_id", "component", "expected_revision", "edits",
          "idempotency_key", "answers", "created_by", "message"}
EDIT_FIELDS = {"op", "path", "value", "unit"}
ANSWER_FIELDS = {"code", "path", "asked_at_revision", "source"}


@dataclass(frozen=True)
class Change:
    project_id: str
    component: str
    expected_revision: int
    edits: tuple[drafts.Edit, ...]
    key: str
    answers: tuple[Mapping[str, Any], ...]
    message: str


def _refuse(code: str, message: str, next_action: str, **more: Any) -> DiagnosticError:
    return DiagnosticError([Diagnostic(code=code, message=message, next_action=next_action,
                                       **more)])


def parse(data: Any) -> Change:
    """The change in ``data`` (the parsed JSON), or DiagnosticError naming what is wrong."""
    def bad(message: str, path: str | None = None) -> DiagnosticError:
        return _refuse("DRAFT_CHANGE_INVALID", message, "Write the file again from the Robot "
                       "Designer.", **({"path": path} if path else {}))

    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise bad(f"this is not an {SCHEMA} file")
    version = str(data.get("version", ""))
    if version.split(".")[0] != str(MAJOR):
        raise _refuse("DRAFT_CHANGE_UNSUPPORTED_VERSION", f"this RDSA reads {SCHEMA} {MAJOR}.x",
                      "Open it with an RDSA that reads this version.", expected=f"{MAJOR}.x",
                      observed=version)
    unknown = sorted(set(data) - FIELDS)
    if unknown:  # refuse rather than drop what this version does not understand
        raise bad(f"unknown fields: {', '.join(unknown)}", unknown[0])
    project_id, component = data.get("project_id"), data.get("component")
    if not isinstance(project_id, str) or not isinstance(component, str) or not component:
        raise bad("project_id and component are required", "component")
    revision = data.get("expected_revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise bad("expected_revision is a revision number", "expected_revision")
    items = data.get("edits")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_EDITS:
        raise bad(f"edits is a list of 1 to {MAX_EDITS} edits", "edits")
    edits: list[drafts.Edit] = []
    for index, item in enumerate(items):
        where = f"edits[{index}]"
        if not isinstance(item, dict) or set(item) - EDIT_FIELDS or "op" not in item \
                or not isinstance(item.get("path"), str):
            raise bad("an edit has op, path and optionally value and unit", where)
        if item["op"] not in ("set", "add", "remove"):
            raise bad("a change file sets, adds and removes; it creates no component", where)
        if item["path"].split("/")[0] != component:
            raise _refuse("DRAFT_INVALID_PATH", f"the edit is not on component {component}",
                          "Write the file again from the Robot Designer.", path=where,
                          observed=item["path"], expected=component)
        edits.append(drafts.Edit(op=item["op"], path=item["path"], value=item.get("value"),
                                 unit=item.get("unit")))
    key = data.get("idempotency_key")
    if not isinstance(key, str) or not drafts.KEY.fullmatch(key):
        raise bad("idempotency_key is 8-128 letters, digits and _ . : -", "idempotency_key")
    answers = data.get("answers", [])
    if not isinstance(answers, list) or any(
            not isinstance(a, dict) or set(a) - ANSWER_FIELDS or not isinstance(a.get("code"), str)
            for a in answers):
        raise bad("answers are {code, path, asked_at_revision, source}", "answers")
    message = data.get("message", "")
    return Change(project_id=project_id, component=component, expected_revision=revision,
                  edits=tuple(edits), key=key, answers=tuple(answers),
                  message=message if isinstance(message, str) else "")


def read(path: Path) -> Change:
    """The change file at ``path``. Only JSON is read; nothing in it is run."""
    if path.stat().st_size > MAX_BYTES:
        raise _refuse("DRAFT_CHANGE_INVALID", "a change file is at most 4 MiB",
                      "Check that this is a change file.", observed=path.stat().st_size)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise _refuse("DRAFT_CHANGE_INVALID", f"the file is not JSON: {error}",
                      "Write the file again from the Robot Designer.") from None
    return parse(data)


def apply(store: Any, name: str, change: Change) -> drafts.Applied:
    """Apply ``change`` to the draft ``name`` as one revision, or raise and write nothing.

    The draft must be the project the file was made from (its id), and the head must still be
    the revision the file was made on."""
    opened = store.open(name)
    found = opened.manifest.get("id")
    if found != change.project_id:
        raise _refuse("DRAFT_CHANGE_OTHER_PROJECT", f"the file was made from project "
                      f"{change.project_id}, not {found}", "Name the draft the file came from.",
                      expected=change.project_id, observed=found)
    message = change.message or f"designer change from revision {change.expected_revision}"
    return drafts.edit(store, name, change.expected_revision, list(change.edits),
                       key=change.key, message=message[:200])
