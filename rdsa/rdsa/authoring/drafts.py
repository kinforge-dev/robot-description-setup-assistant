"""Drafts of robot definitions that an agent edits in small, checked batches (#298).

A draft is a #294 project: its components are RobotDefinition drafts, saved as immutable
revisions. An edit names a field by a stable entity path made of ids, not list positions::

    <component>/links/<link id>/geometry/<geometry id>/mesh/unit
    <component>/joints/<joint id>/axis
    <component>/frames/<frame id>/transform/translation_m

``set`` replaces the value at the path, ``add`` appends an item (with an ``id``) to a list,
``remove`` takes one out by its id. ``create`` starts a component from a document. A batch is
applied to copies and validated as a whole: if one edit is invalid, none is saved. The batch
goes in as one new revision from ``expected_revision``; a newer head gives
PROJECT_REVISION_CONFLICT and nothing is written.

An idempotency key makes a retry safe. The request's digest is kept in the project's
append-only evidence: the same key and request answer with the revision saved the first time,
and the same key with another request is DRAFT_KEY_REUSED.

``questions`` turns the readiness of a profile into questions whose paths are entity paths, so
that the answer is one ``set`` edit. ``finalize`` approves a component, in a call of its own.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from rdsa.contracts import definition as D
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

Op = Literal["create", "set", "add", "remove"]
COLLECTIONS = ("links", "joints", "frames", "geometry", "sources")
SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")
INDEX = re.compile(r"([a-z_]+)\[(\d+)\]")
KEY = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")


def problem(code: str, message: str, next_action: str, **more: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, next_action=next_action, **more)


@dataclass(frozen=True)
class Edit:
    op: Op
    path: str
    value: Any = None
    unit: str | None = None  # for a number: "mm", "deg", ... converted where the loader does


@dataclass(frozen=True)
class Applied:
    revision: int
    changed: tuple[str, ...]  # entity paths written
    components: tuple[str, ...]
    warnings: tuple[Diagnostic, ...] = ()
    reused: bool = False  # the same idempotent request answered again


def edits_of(items: Iterable[Mapping[str, Any] | Edit]) -> list[Edit]:
    return [item if isinstance(item, Edit) else Edit(**item) for item in items]


# Entity paths ------------------------------------------------------------------------------


def _segments(path: str) -> list[str]:
    parts = path.split("/")
    if not parts or any(not SEGMENT.fullmatch(p) or set(p) == {"."} for p in parts):
        raise DiagnosticError([problem(
            "DRAFT_INVALID_PATH", "a path is ids and field names separated by /",
            "Write a path such as arm/joints/j1/axis.", observed=path)])
    return parts


def _find(items: list[Any], key: str, path: str) -> int:
    for index, item in enumerate(items):
        if isinstance(item, dict) and item.get("id") == key:
            return index
    raise DiagnosticError([problem(
        "DRAFT_UNKNOWN_ENTITY", f"nothing has the id {key}", "List the draft's ids with "
        "open_draft, or add the item first.", observed=path, entity=key)])


def _walk(document: dict[str, Any], parts: Sequence[str], path: str) -> tuple[Any, str]:
    """The container of the last segment, and that segment, with ids looked up in lists."""
    node: Any = document
    i = 0
    while i < len(parts) - 1:
        name = parts[i]
        if isinstance(node, dict):
            if name not in node or node[name] is None:
                if name in COLLECTIONS:
                    node[name] = []
                else:
                    node[name] = {}
            node = node[name]
        elif isinstance(node, list):
            node = node[_find(node, name, path)]
        else:
            raise DiagnosticError([problem("DRAFT_INVALID_PATH", f"{name} is not inside a "
                                           "list or object", "Check the path.", observed=path)])
        i += 1
    return node, parts[-1]


def entity_path(component: str, document: Mapping[str, Any], path: str | None) -> str | None:
    """links[1].geometry[0].mesh.unit -> <component>/links/link1/geometry/link1_visual/mesh/unit"""
    if path is None:
        return None
    node: Any = document
    out = [component]
    for piece in path.split("."):
        match = INDEX.fullmatch(piece)
        if match and isinstance(node, Mapping):
            items = node.get(match.group(1)) or []
            index = int(match.group(2))
            item = items[index] if index < len(items) else {}
            out += [match.group(1), str(item.get("id", index))]
            node = item
        else:
            out.append(piece)
            node = node.get(piece, {}) if isinstance(node, Mapping) else {}
    return "/".join(out)


# Applying a batch ----------------------------------------------------------------------------


def _value(edit: Edit) -> Any:
    if edit.unit is None:
        return copy.deepcopy(edit.value)
    return {"value": edit.value, "unit": edit.unit}  # the loader converts it once (D.UNITS)


def apply(documents: Mapping[str, dict[str, Any]], edits: Sequence[Edit]
          ) -> tuple[dict[str, dict[str, Any]], list[str], list[Diagnostic]]:
    """New documents with the edits made, the paths changed, and why an edit is refused.
    Nothing in ``documents`` is changed."""
    out = {key: copy.deepcopy(value) for key, value in documents.items()}
    changed: list[str] = []
    found: list[Diagnostic] = []
    for index, edit in enumerate(edits):
        where = f"edits[{index}]"
        try:
            parts = _segments(edit.path)
            component = parts[0]
            if edit.op == "create":
                if len(parts) != 1 or not isinstance(edit.value, dict):
                    raise DiagnosticError([problem(
                        "DRAFT_INVALID_EDIT", "create takes a component id and a document",
                        "Give path <id> and value {...}.", observed=edit.path)])
                if component in out:
                    raise DiagnosticError([problem(
                        "DRAFT_EXISTS", f"the draft has a component {component}",
                        "Edit it, or remove it first.", entity=component)])
                out[component] = {**copy.deepcopy(edit.value), "id": component}
                changed.append(component)
                continue
            if component not in out:
                raise DiagnosticError([problem(
                    "DRAFT_UNKNOWN_ENTITY", f"the draft has no component {component}",
                    "Create it first.", entity=component, observed=edit.path)])
            if len(parts) < 2:
                raise DiagnosticError([problem(
                    "DRAFT_INVALID_EDIT", "set, add and remove need a field after the "
                    "component", "Give a path such as arm/joints/j1/axis.", observed=edit.path)])
            if parts[1] in ("id", "schema", "version"):
                raise DiagnosticError([problem(
                    "DRAFT_INVALID_EDIT", f"{parts[1]} of a component is not edited",
                    "Create a component under the new id instead.", observed=edit.path)])
            node, last = _walk(out[component], parts[1:], edit.path)
            if not isinstance(node, (dict, list)):  # the path goes on below a value (#456)
                parent = "/".join(parts[:-1])
                raise DiagnosticError([problem(
                    "DRAFT_INVALID_PATH", f"{parent} is a {type(node).__name__} value, so it "
                    f"has no field {last}", f"Set {parent} itself, without /{last}.",
                    observed=edit.path, expected=parent)])
            if edit.op == "set":
                if isinstance(node, list):
                    node[_find(node, last, edit.path)] = _value(edit)
                else:
                    node[last] = _value(edit)
            elif edit.op == "add":
                items = node.setdefault(last, []) if isinstance(node, dict) else None
                if not isinstance(items, list) or not isinstance(edit.value, dict) \
                        or "id" not in edit.value:
                    raise DiagnosticError([problem(
                        "DRAFT_INVALID_EDIT", "add puts an item with an id into a list",
                        "Give a list path and a value with an id.", observed=edit.path)])
                if any(isinstance(i, dict) and i.get("id") == edit.value["id"] for i in items):
                    raise DiagnosticError([problem(
                        "DRAFT_EXISTS", f"{edit.value['id']} is there already", "Set its "
                        "fields instead, or remove it first.", entity=str(edit.value["id"]))])
                items.append(_value(edit))
            elif edit.op == "remove":
                if not isinstance(node, list):
                    raise DiagnosticError([problem(
                        "DRAFT_INVALID_EDIT", "remove takes an item of a list by its id",
                        "Give a path such as arm/joints/j2.", observed=edit.path)])
                node.pop(_find(node, last, edit.path))
            else:
                raise DiagnosticError([problem("DRAFT_INVALID_EDIT", f"no operation {edit.op}",
                                               "Use create, set, add or remove.")])
            changed.append(edit.path)
        except DiagnosticError as error:
            found += [d.model_copy(update={"path": d.path or where}) for d in error.diagnostics]
    return out, changed, found


def request_digest(edits: Sequence[Edit], expected_revision: int) -> str:
    text = json.dumps([expected_revision, [[e.op, e.path, e.value, e.unit] for e in edits]],
                      sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _documents(opened: Any) -> dict[str, dict[str, Any]]:
    return {key: value.dump() for key, value in opened.head.components.items()}


def _check(documents: Mapping[str, dict[str, Any]], touched: Iterable[str]
           ) -> tuple[list[D.RobotDefinition], list[Diagnostic], list[Diagnostic]]:
    """The validated definitions of the touched components, errors (with entity paths) and
    warnings."""
    definitions: list[D.RobotDefinition] = []
    errors: list[Diagnostic] = []
    warnings: list[Diagnostic] = []
    for key in dict.fromkeys(touched):
        if key not in documents:
            continue
        found, diagnostics = D.validate(documents[key])
        for d in diagnostics:
            d = d.model_copy(update={"path": entity_path(key, documents[key], d.path)})
            (errors if d.severity == "error" else warnings).append(d)
        if found is not None:
            definitions.append(found)
    return definitions, errors, warnings


def edit(store: Any, name: str, expected_revision: int, edits: Sequence[Edit], *,
         key: str | None = None, message: str = "") -> Applied:
    """Apply the batch atomically as one revision, or raise with every reason and write
    nothing."""
    if key is not None and not KEY.fullmatch(key):
        raise DiagnosticError([problem("DRAFT_INVALID_KEY", "an idempotency key is 8-128 "
                                       "letters, digits and _ . : -", "Give a UUID.",
                                       path="idempotency_key")])
    digest = request_digest(edits, expected_revision)
    if key is not None:
        records, _ = store.evidence(name)
        for record in records:
            if record.get("kind") == "draft_edit" and record.get("key") == key:
                if record.get("request") != digest:
                    raise DiagnosticError([problem(
                        "DRAFT_KEY_REUSED", "this idempotency key was used for another request",
                        "Use a new key for a new request.", entity=key,
                        expected=record.get("request"), observed=digest)])
                return Applied(revision=int(record["revision"]), changed=tuple(record["changed"]),
                               components=tuple(record["components"]), reused=True)
    opened = store.open(name)
    if opened.revision != expected_revision:
        # The base first: an edit made on an older revision may name what a newer one deleted,
        # and its answer is the conflict, not that the entity is gone (#476).
        store._expect(store.folder(name), opened.head, expected_revision,
                      [e.path.split("/")[0] for e in edits])
    documents, changed, refused = apply(_documents(opened), edits)
    touched = [p.split("/")[0] for p in changed]
    definitions, errors, warnings = _check(documents, touched)
    if refused or errors:
        raise DiagnosticError([*refused, *errors])
    saved = store.save(name, expected_revision, components=definitions,
                       message=message or "edit")
    components = tuple(dict.fromkeys(touched))
    if key is not None:
        store.append_evidence(name, {"kind": "draft_edit", "key": key, "request": digest,
                                     "revision": saved.revision.number, "changed": changed,
                                     "components": list(components)})
    return Applied(revision=saved.revision.number, changed=tuple(changed),
                   components=components, warnings=tuple(warnings))


# Questions and approval ------------------------------------------------------------------------


def snapshot(store: Any, name: str, expected_revision: int | None = None) -> Any:
    """One opened revision of a draft, which readiness, approval, identity and the revision an
    answer reports all read (#449). With expected_revision, another head is
    PROJECT_REVISION_CONFLICT."""
    opened = store.open(name)
    if expected_revision is not None and opened.revision != expected_revision:
        from rdsa.project.store import ProjectError

        raise ProjectError("PROJECT_REVISION_CONFLICT", "the draft is not at the revision you "
                           "reviewed", entity=name, path="expected_revision",
                           expected=expected_revision, observed=opened.revision,
                           next_action="Open the draft again, review the newest revision and "
                                       "call again with it. Nothing was approved.")
    return opened


def questions(store: Any, name: str, component: str, profile: str,
              opened: Any = None) -> list[Diagnostic]:
    """What ``profile`` still needs of the component, each with an entity path to set. Of the
    revision opened, when the caller gives it, so that its answer names the same revision."""
    opened = opened if opened is not None else store.open(name)
    definition = opened.head.components.get(component)
    if definition is None:
        raise DiagnosticError([problem("DRAFT_UNKNOWN_ENTITY", f"the draft has no component "
                                       f"{component}", "Create it first.", entity=component)])
    document = definition.dump()
    return [q.model_copy(update={"path": entity_path(component, document, q.path)})
            for q in D.readiness(definition, profile).questions]


def finalize(store: Any, name: str, component: str, profile: str,
             opened: Any = None) -> D.Component:
    """The approved component, or DiagnosticError with the questions still open. RDSA fills in
    no fact here: approval is a separate call from every edit, and only answers count. The
    questions and the approval read one revision, opened (#449): an edit saved in between
    cannot put another revision's geometry under this one's number."""
    opened = opened if opened is not None else store.open(name)
    open_ = questions(store, name, component, profile, opened)
    if open_:
        raise DiagnosticError(open_)
    return D.approve(opened.head.components[component], profile)
