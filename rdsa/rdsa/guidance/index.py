"""The guidance index (#325): curated text joined with what this installation declares.

build() reads the curated diagnostics, questions and examples of this package, and the tools,
targets, execution profiles, named frames and installed runtimes of the process it runs in. It
reads no user file and no network, and starts nothing: a runtime is only asked for its version.
An entry whose tool, target, profile or runtime is not here stays in the index, marked
unavailable with the reason, so an agent learns what is missing instead of a call that fails.
"""
from __future__ import annotations

import difflib
import hashlib
import importlib.metadata
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from rdsa.contracts.diagnostics import CATEGORIES, Diagnostic
from rdsa.guidance import curated, examples
from rdsa.guidance.model import (
    KINDS,
    Availability,
    Card,
    Entry,
    Example,
    NextCall,
    Page,
    Requires,
    Support,
)

PAGE = 20
MAX_PAGE = 50
ID = re.compile(r"^[a-z]+:[A-Za-z0-9_.*-]+$")


def _sha(data: Any) -> str:
    text = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def schema_digest(model: type[BaseModel]) -> str:
    """Of what a call may hold: field names, types, required fields, enums and bounds.
    Descriptions and titles are left out, so rewording a field does not make examples stale."""
    def strip(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items()
                    if k not in ("description", "title", "examples")}
        if isinstance(node, list):
            return [strip(v) for v in node]
        return node
    return _sha(strip(model.model_json_schema()))


def _range_ok(version: str, wanted: str) -> bool:
    """version within a range such as ">=4.2,<5" (comparisons of dotted numbers only)."""
    def parts(text: str) -> tuple[int, ...]:
        return tuple(int(p) for p in re.findall(r"\d+", text)[:3])
    have = parts(version)
    for term in filter(None, (t.strip() for t in wanted.split(","))):
        op, number = re.fullmatch(r"(>=|<=|==|<|>)\s*([\d.]+)", term).groups()  # type: ignore[union-attr]
        other = parts(number)
        width = max(len(have), len(other))
        a, b = have + (0,) * (width - len(have)), other + (0,) * (width - len(other))
        if not {">=": a >= b, "<=": a <= b, "==": a == b, "<": a < b, ">": a > b}[op]:
            return False
    return True


def installed(name: str) -> str | None:
    """The version of an installed Python distribution, without importing it."""
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _missing(code: str, message: str, category: str, **fields: Any) -> Diagnostic:
    return Diagnostic(code=code, severity="warning", category=category,  # type: ignore[arg-type]
                      message=message, **fields)


@dataclass
class Installation:
    """What this process has. tools maps a tool name to its input model."""

    tools: Mapping[str, type[BaseModel]]
    targets: Any = None  # rdsa.targets.Registry
    profiles: Mapping[str, Any] | None = None  # rdsa.doctor.profiles.PROFILES
    version_of: Callable[[str], str | None] = installed
    rdsa_version: str = ""

    def check(self, needs: Requires) -> list[Diagnostic]:
        """Why needs cannot be met here; empty when they can."""
        found = []
        for tool in needs.tools:
            if tool not in self.tools:
                found.append(_missing("GUIDANCE_TOOL_ABSENT", f"this server has no tool {tool}",
                                      "environment", entity=tool,
                                      next_action="Use get_capabilities for the tools here."))
        ids = self.targets.ids() if self.targets is not None else []
        for target in needs.targets:
            if target not in ids:
                found.append(_missing("GUIDANCE_TARGET_ABSENT", f"there is no target {target} "
                                      "here", "environment", entity=target, expected=ids))
        for profile in needs.profiles:
            if profile not in (self.profiles or {}):
                found.append(_missing("GUIDANCE_PROFILE_ABSENT", f"there is no execution "
                                      f"profile {profile} here", "environment", entity=profile,
                                      expected=sorted(self.profiles or {})))
        for runtime, wanted in sorted(needs.runtimes.items()):
            version = self.version_of(runtime)
            if version is None:
                found.append(_missing(
                    "GUIDANCE_RUNTIME_MISSING", f"{runtime} is not installed here, so this "
                    "was not run and is not claimed", "environment", entity=runtime,
                    expected=wanted, next_action=f"Install {runtime} {wanted} to run it."))
            elif not _range_ok(version, wanted):
                found.append(_missing(
                    "GUIDANCE_RUNTIME_MISMATCH", f"{runtime} {version} is installed; this was "
                    f"reviewed for {wanted}, so it does not apply as written", "environment",
                    entity=runtime, expected=wanted, observed=version,
                    next_action=f"Install {runtime} {wanted}, or treat the guidance as "
                                "unverified for this version."))
        if needs.gpu:
            found.append(_missing(
                "GUIDANCE_GPU_UNVERIFIED", "this needs a GPU runtime; RDSA detects no GPU and "
                "claims no run on one", "environment",
                next_action="Run it on a machine with a supported GPU and record the result."))
        return found


def _calls(calls: Iterable[dict[str, Any]], here: Installation
           ) -> tuple[tuple[NextCall, ...], list[Diagnostic]]:
    """The calls whose tool is here and whose arguments fit its schema; and why others not."""
    kept, problems = [], []
    for raw in calls:
        next_call = NextCall.model_validate(raw)
        model = here.tools.get(next_call.tool)
        if model is None:
            problems.append(_missing("GUIDANCE_TOOL_ABSENT", f"this server has no tool "
                                     f"{next_call.tool}", "environment", entity=next_call.tool))
            continue
        try:
            model.model_validate({**next_call.arguments, **next_call.sample})
        except ValidationError as error:
            problems.append(_missing(
                "GUIDANCE_CALL_STALE", f"the suggested {next_call.tool} call no longer fits "
                f"its schema: {error.errors()[0]['msg']}", "internal", entity=next_call.tool,
                next_action="Report this; the guidance needs review."))
            continue
        kept.append(next_call)
    return tuple(kept), problems


def _category(code: str) -> str | None:
    return next((c for start, c in CATEGORIES if code.startswith(start)), None)


def _availability(reasons: list[Diagnostic]) -> Availability:
    return Availability(status="unavailable" if reasons else "available",
                        reasons=tuple(reasons))


def _curated(here: Installation, revision: str) -> list[Entry]:
    entries = []
    for raw in curated.DIAGNOSTICS:
        raw = dict(raw)
        code = raw.pop("code")
        calls, problems = _calls(raw.pop("next_calls", ()), here)
        applies = Requires.model_validate(raw.pop("applies", {}))
        raw.pop("severity", None)
        entries.append(Entry(id=f"diagnostic:{code}", kind="diagnostic", category=_category(code),
                             next_calls=calls, applies=applies, source_revision=revision,
                             availability=Availability(status="available",
                                                       reasons=tuple(problems)), **raw))
    for raw in curated.QUESTIONS:
        raw = dict(raw)
        name = raw.pop("name")
        calls, problems = _calls(raw.pop("next_calls", ()), here)
        entries.append(Entry(id=f"question:{name}", kind="question", category="input",
                             next_calls=calls, source_revision=revision,
                             availability=Availability(status="available",
                                                       reasons=tuple(problems)), **raw))
    return entries


def _frames(revision: str) -> list[Entry]:
    from rdsa.service.parts import FRAME_CONVENTIONS

    return [Entry(id=f"frame:{name}", kind="frame", version=1, title=f"The {name} frame of a "
                  "catalog part", summary=text, units=("m", "rad"), source="declared",
                  source_revision=revision,
                  recovery=("describe_part gives each part's frames, with their source; a "
                            "frame the catalog does not have is reported unknown.",),
                  next_calls=(NextCall(tool="describe_part", arguments={},
                                       fill={"id": "a part id from search_parts"},
                                       sample={"id": "ur5e"},
                                       why="Read the part's frames."),))
            for name, text in FRAME_CONVENTIONS.items()]


def _targets(here: Installation, revision: str) -> list[Entry]:
    if here.targets is None:
        return []
    registry = here.targets
    entries = []
    declared = {row["id"]: row for row in registry.capabilities()}
    for target_id in registry.ids():
        target = registry.get(target_id)
        row = declared[target_id]
        reasons = [Diagnostic.model_validate(d) for d in row["export"]["missing"]]
        if not row["export"]["available"] and not reasons:
            reasons.append(_missing("GUIDANCE_TARGET_UNAVAILABLE", f"{target_id} cannot "
                                    "export here", "environment", entity=target_id))
        levels = sorted((row.get("verify") or {}).keys())
        entries.append(Entry(
            id=f"target:{target_id}", kind="target", version=1, title=target.title,
            summary=f"{target.format} for {target.target_version}, writer version "
                    f"{target.version}." + (f" Verification levels: {', '.join(levels)}."
                                            if levels else " No verifier."),
            facts={"format": target.format, "version": target.version,
                   "target_version": target.target_version, "levels": levels,
                   "support": dict(target.support), "notes": dict(target.notes)},
            next_calls=(NextCall(tool="export_model", arguments={"target": target_id},
                                 fill={"model": "the handle resolve_assembly returned"},
                                 sample={"model": "mdl_0123"},
                                 why=f"Export a resolved model as {target_id}."),)
            if "export_model" in here.tools else (),
            source="declared", source_revision=revision, availability=_availability(reasons)))
    features = set(curated.FEATURES)
    for target_id in registry.ids():
        features |= {p for p in registry.get(target_id).support if not any(c in p for c in "*?[")}
    for feature in sorted(features):
        rows = []
        for target_id in registry.ids():
            support, note = registry.get(target_id).support_of(feature)
            rows.append(Support(target=target_id, support=support, note=note))
        kept = [r.target for r in rows if r.support in ("preserved", "mapped")]
        approximated = [r.target for r in rows if r.support == "approximated"]
        lost = [r.target for r in rows if r.support in ("unsupported", "unchecked")]
        recovery = []
        calls: list[NextCall] = []
        if kept:
            recovery.append(f"Held by {', '.join(kept)}.")
        if approximated:
            recovery.append(f"Approximated by {', '.join(approximated)}: only after the user "
                            f"agrees, with allow_approximations [\"{feature}\"].")
            if "export_model" in here.tools:
                calls.append(NextCall(tool="export_model", arguments={
                    "target": approximated[0], "allow_approximations": [feature]},
                    fill={"model": "the handle resolve_assembly returned"},
                    sample={"model": "mdl_0123"},
                    why=f"Export to {approximated[0]} with the approximation the user agreed "
                        "to."))
        if lost:
            recovery.append(f"Not held by {', '.join(lost)}: strict export stops; strict false "
                            "drops it and reports the loss.")
        if kept and "export_model" in here.tools:
            calls.insert(0, NextCall(tool="export_model", arguments={"target": kept[0]},
                                     fill={"model": "the handle resolve_assembly returned"},
                                     sample={"model": "mdl_0123"},
                                     why=f"Export to {kept[0]}, which holds {feature}."))
        entries.append(Entry(
            id=f"feature:{feature}", kind="feature", version=1, title=f"Feature {feature}",
            summary=curated.FEATURES.get(feature, f"The model feature {feature}."),
            losses=tuple(rows), recovery=tuple(recovery), next_calls=tuple(calls),
            related=("diagnostic:TARGET_FEATURE_UNSUPPORTED",
                     "diagnostic:TARGET_APPROXIMATION_NEEDS_CONSENT"),
            source="declared", source_revision=revision))
    return entries


def _profiles(here: Installation, revision: str) -> list[Entry]:
    entries = []
    for name, profile in sorted((here.profiles or {}).items()):
        text = dict(curated.PROFILES.get(name, {}))
        applies = Requires.model_validate(text.pop("applies", {}))
        reasons = here.check(applies)
        entries.append(Entry(
            id=f"profile:{name}", kind="profile", version=text.pop("version", 1),
            title=profile.title, summary=text.pop("summary", profile.title), applies=applies,
            next_calls=(NextCall(tool="diagnose_description", arguments={"profiles": [name]},
                                 fill={"path": "the description, relative to the input folder"},
                                 sample={"path": "my_robot_description"},
                                 why=f"Run the static checks, then {name}."),)
            if "diagnose_description" in here.tools else (),
            source="curated" if name in curated.PROFILES else "declared",
            source_revision=revision, availability=_availability(reasons), **text))
    return entries


def _examples(here: Installation, revision: str, extra: Iterable[dict[str, Any]] = ()
              ) -> tuple[list[Entry], dict[str, Example]]:
    entries, found = [], {}
    for raw in [*examples.EXAMPLES, *extra]:
        example = Example.model_validate(raw)
        reasons = here.check(example.requires.model_copy(update={
            "tools": tuple(dict.fromkeys((example.tool, *example.requires.tools)))}))
        model = here.tools.get(example.tool)
        if model is not None:
            digest = schema_digest(model)
            if digest != example.schema_digest:
                reasons.append(_missing(
                    "GUIDANCE_EXAMPLE_STALE", f"the input schema of {example.tool} changed "
                    f"since example {example.id} v{example.version} was reviewed", "internal",
                    entity=example.id, expected=example.schema_digest, observed=digest,
                    next_action="Do not copy this call; read the tool's schema."))
            try:
                model.model_validate(example.arguments)
            except ValidationError as error:
                reasons.append(_missing(
                    "GUIDANCE_EXAMPLE_STALE", f"example {example.id} no longer fits the schema "
                    f"of {example.tool}: {error.errors()[0]['msg']}", "internal",
                    entity=example.id))
        then, stale = _calls(example.then, here)
        reasons += stale
        found[example.id] = example
        entries.append(Entry(
            id=f"example:{example.id}", kind="example", version=example.version,
            title=example.title,
            summary=example.summary or (
                f"{example.tool} answers {example.expect.status}"
                + (f" with {', '.join(example.expect.codes)}" if example.expect.codes else "")
                + (f", asking for {example.expect.needs_field}"
                   if example.expect.needs_field else "") + "."),
            next_calls=(NextCall(tool=example.tool, arguments=example.arguments,
                                 why="The reviewed call."), *then),
            related=example.shows, applies=example.requires,
            facts={"expect": example.expect.model_dump(mode="json"),
                   "input_root": example.input_root, "schema_digest": example.schema_digest},
            source="curated", source_revision=revision, availability=_availability(reasons)))
    return entries, found


# Words that would match nearly every entry, left out of a search.
STOP_WORDS = frozenset({"a", "an", "and", "the", "of", "to", "in", "on", "for", "from", "with",
                        "by", "at", "is", "it", "my", "i", "me", "how", "do", "can", "or",
                        "into", "this", "that", "what", "use"})


def _score(entry: Entry, words: list[str]) -> int:
    """How many of the words an entry has: in its id, title, summary or the tools of its next
    calls, as a whole word or the start of one; create_draft also counts as create and draft."""
    if not words:
        return 0
    text = " ".join((entry.id, entry.title, entry.summary,
                     *(call.tool for call in entry.next_calls))).lower()
    tokens = {*re.split(r"\W+", text), *re.split(r"[\W_]+", text)} - {""}
    return sum(1 for word in words if word in tokens or (len(word) >= 3 and any(
        token.startswith(word) for token in tokens)))


class Index:
    def __init__(self, entries: list[Entry], found: dict[str, Example], revision: str) -> None:
        self.entries = {e.id: e for e in entries}
        self.examples = found
        self.revision = revision
        # Each entry lists the examples that show it.
        for example in found.values():
            for target in example.shows:
                held = self.entries.get(target)
                if held is not None and f"example:{example.id}" not in held.examples:
                    self.entries[target] = held.model_copy(update={
                        "examples": (*held.examples, f"example:{example.id}")})

    def get(self, key: str) -> Entry | None:
        """An entry by id; a bare code such as MESH_MISSING means its diagnostic."""
        key = key.strip()
        if ":" not in key:
            key = f"diagnostic:{key}"
        return self.entries.get(key)

    def near(self, key: str, count: int = 5) -> list[str]:
        key = key.strip()
        names = list(self.entries)
        bare = {e.split(":", 1)[1]: e for e in names}
        found = difflib.get_close_matches(key, names, n=count, cutoff=0.5)
        found += [bare[m] for m in difflib.get_close_matches(key, list(bare), n=count,
                                                              cutoff=0.5)]
        return list(dict.fromkeys(found))[:count]

    def search(self, query: str = "", kind: str | None = None, available_only: bool = False,
               cursor: str | None = None, limit: int = PAGE) -> Page:
        words = [w for w in dict.fromkeys(re.split(r"\W+", query.lower()))
                 if w and w not in STOP_WORDS]
        scored = []
        for entry in self.entries.values():
            if kind and entry.kind != kind:
                continue
            if available_only and entry.availability.status != "available":
                continue
            score = _score(entry, words)
            if score or not words:
                scored.append((score, entry))
        # Any word finds an entry (#484); the entries with more of the words come first, and
        # among equals a reviewed route (an example) before the codes it explains (#492).
        scored.sort(key=lambda pair: (-pair[0], not (pair[0] and pair[1].kind == "example"),
                                      KINDS.index(pair[1].kind), pair[1].id))
        rows = [entry for _score_, entry in scored]
        start = 0
        if cursor:
            start = self.offset(cursor)
        limit = max(1, min(limit, MAX_PAGE))
        page = rows[start:start + limit]
        after = start + len(page)
        return Page(revision=self.revision, total=len(rows), entries=tuple(
            Card(id=e.id, kind=e.kind, title=e.title, status=e.availability.status)
            for e in page), next_cursor=f"{self.revision[7:19]}.{after}"
            if after < len(rows) else None)

    def offset(self, cursor: str) -> int:
        from rdsa.contracts.diagnostics import DiagnosticError

        match = re.fullmatch(r"([0-9a-f]{12})\.(\d{1,6})", cursor)
        if match is None or match.group(1) != self.revision[7:19]:
            raise DiagnosticError([Diagnostic(
                code="GUIDANCE_CURSOR_STALE", category="input", path="cursor",
                message="this cursor belongs to another revision of the index, or is not one",
                next_action="Search again without a cursor.")])
        return int(match.group(2))


def build(here: Installation, extra_examples: Iterable[dict[str, Any]] = ()) -> Index:
    curated_revision = _sha({"diagnostics": curated.DIAGNOSTICS, "questions": curated.QUESTIONS,
                             "profiles": curated.PROFILES, "features": curated.FEATURES,
                             "examples": examples.EXAMPLES})
    revision = f"rdsa {here.rdsa_version} curated {curated_revision[7:19]}"
    entries = [*_curated(here, revision), *_frames(revision), *_targets(here, revision),
               *_profiles(here, revision)]
    example_entries, found = _examples(here, revision, extra_examples)
    entries += example_entries
    index_revision = _sha([e.model_dump(mode="json") for e in entries])
    return Index(entries, found, index_revision)


def default_installation(context: Any = None) -> Installation:
    """This process: the MCP tools, the context's registry (or the default one) and Doctor's
    profiles."""
    from rdsa.doctor.profiles import PROFILES
    from rdsa.operations import operations

    TOOLS = operations()

    registry = getattr(context, "registry", None)
    if registry is None:
        from rdsa.targets.builtin import default_registry

        registry = default_registry()
    return Installation(tools={name: tool.input for name, tool in TOOLS.items()},
                        targets=registry, profiles=PROFILES,
                        rdsa_version=installed("rdsa") or "source")
