"""A workcell's components: what it asks for, the lock, and the operations on them (#320).

A workcell is a folder with two files that belong in version control::

    rdsa-components.json   what the workcell asks for, and which components each assembly uses
    rdsa-components.lock   every release chosen, its revision, assets and who asked for it

and a folder ``.rdsa-components/history`` with each lock written before, for rollback. The
lock has only ids, releases, revisions, provider names and relative asset paths: no folder of
this computer and no token, so two computers with registries in different places write the
same bytes. Writing is a temporary file and one rename; a failed resolve or update leaves the
lock as it was.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rdsa.contracts.diagnostics import Diagnostic

from .manifest import ComponentError, canonical, check_assets, normal_id, problem
from .providers import Registry
from .solver import ROOT, SCHEMAS, Resolved, chain, solve
from .version import Constraint

WORKCELL = "rdsa-components.json"
LOCK = "rdsa-components.lock"
HISTORY = ".rdsa-components/history"
WORKCELL_SCHEMA = "rdsa.workcell"
LOCK_SCHEMA = "rdsa.components-lock"
VERSION = "1.0"


def lock_of(resolved: Resolved, requires: Mapping[str, str]) -> dict[str, Any]:
    packages = []
    for component in sorted(resolved.packages):
        item = resolved.packages[component]
        packages.append({
            "id": item.id, "release": item.release, "revision": item.revision,
            "provider": item.provider, "type": item.type, "identity": item.identity(),
            "dependencies": resolved.dependencies(component),
            "requested_by": resolved.requested_by(component),
            "redistribution": dict(sorted(item.redistribution.items())),
            "origins": [dict(o) for o in item.origins],
            "assets": [a.dump() for a in sorted(item.assets, key=lambda a: a.path)]})
    data = {"schema": LOCK_SCHEMA, "version": VERSION,
            "requires": dict(sorted(requires.items())), "packages": packages}
    return data | {"digest": digest(data)}


def digest(data: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(canonical(
        {k: v for k, v in data.items() if k != "digest"})).hexdigest()


def dumps(data: Mapping[str, Any]) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def diff(old: Mapping[str, Any] | None, new: Mapping[str, Any]) -> dict[str, list[Any]]:
    """What moved between two locks, entry by entry."""
    before = {p["id"]: p for p in (old or {}).get("packages", [])}
    after = {p["id"]: p for p in new.get("packages", [])}
    changed = []
    for component in sorted(set(before) & set(after)):
        a, b = before[component], after[component]
        if (a["release"], a["revision"]) == (b["release"], b["revision"]) \
                and a["dependencies"] == b["dependencies"]:
            continue
        changed.append({
            "id": component, "from": a["release"], "to": b["release"],
            "revision_from": a["revision"], "revision_to": b["revision"],
            "identity_changed": a.get("identity") != b.get("identity")
            or a.get("provider") != b.get("provider")
            or (a["release"] == b["release"] and a["revision"] != b["revision"])})
    return {"added": [{"id": c, "release": after[c]["release"]}
                      for c in sorted(set(after) - set(before))],
            "removed": [{"id": c, "release": before[c]["release"]}
                        for c in sorted(set(before) - set(after))],
            "changed": changed}


def closure(lock: Mapping[str, Any] | None, members: list[str]) -> set[str]:
    packages = {p["id"]: p for p in (lock or {}).get("packages", [])}
    seen: set[str] = set()
    todo = [normal_id(m) for m in members]
    while todo:
        component = todo.pop()
        if component in seen:
            continue
        seen.add(component)
        todo += list(packages.get(component, {}).get("dependencies", {}))
    return seen


@dataclass
class Plan:
    """A staged lock, not written yet unless ``applied``."""

    lock: dict[str, Any]
    changes: dict[str, list[Any]]
    affected_assemblies: list[str]
    review_required: bool
    applied: bool = False
    notes: list[Diagnostic] = field(default_factory=list)


class Workcell:
    def __init__(self, folder: Path, registry: Registry,
                 schemas: Mapping[str, str] = SCHEMAS) -> None:
        self.folder = Path(folder)
        self.registry = registry
        self.schemas = schemas

    # Files ------------------------------------------------------------------------------

    def manifest(self) -> dict[str, Any]:
        path = self.folder / WORKCELL
        if not path.is_file():
            return {"schema": WORKCELL_SCHEMA, "version": VERSION, "requires": {},
                    "assemblies": {}}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema") != WORKCELL_SCHEMA:
            raise ComponentError([problem("COMPONENT_WORKCELL_INVALID", f"{WORKCELL} has "
                                          f"schema {WORKCELL_SCHEMA}", path="schema")])
        data.setdefault("requires", {})
        data.setdefault("assemblies", {})
        data["requires"] = {normal_id(k): str(v) for k, v in data["requires"].items()}
        data["assemblies"] = {str(k): [normal_id(m) for m in v]
                              for k, v in data["assemblies"].items()}
        return data

    def lock(self) -> dict[str, Any] | None:
        path = self.folder / LOCK
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema") != LOCK_SCHEMA:
            raise ComponentError([problem("COMPONENT_LOCK_INVALID", f"{LOCK} has schema "
                                          f"{LOCK_SCHEMA}", path="schema")])
        if data.get("digest") != digest(data):
            raise ComponentError([problem(
                "COMPONENT_LOCK_INVALID", f"{LOCK} was edited by hand: its digest does not "
                "match", "artifact", expected=digest(data), observed=data.get("digest"),
                next_action="Restore it from version control, or resolve again.")])
        return data

    def _write_lock(self, data: Mapping[str, Any]) -> None:
        history = self.folder / HISTORY
        history.mkdir(parents=True, exist_ok=True)
        numbers = sorted(int(p.stem) for p in history.glob("*.json") if p.stem.isdigit())
        text = dumps(data)
        last = (history / f"{numbers[-1]:06d}.json") if numbers else None
        if last is None or last.read_text(encoding="utf-8") != text:
            _write(history / f"{(numbers[-1] if numbers else 0) + 1:06d}.json", text)
        _write(self.folder / LOCK, text)

    def _write_manifest(self, data: Mapping[str, Any]) -> None:
        _write(self.folder / WORKCELL, dumps(data))

    # Operations ---------------------------------------------------------------------------

    def search(self, text: str = "", kind: str | None = None) -> list[Any]:
        return self.registry.search(text, kind)

    def add(self, component: str, constraint: str = "*",
            assembly: str | None = None) -> dict[str, Any]:
        """Ask for a component explicitly; checks that some release meets the constraint."""
        component = normal_id(component)
        try:
            parsed = Constraint.parse(constraint)
        except ValueError as error:
            raise ComponentError([problem("COMPONENT_CONSTRAINT_INVALID", str(error),
                                          entity=component)]) from None
        releases = self.registry.releases(component)
        if self.registry.provider(component) is None or not releases:
            raise ComponentError([problem("COMPONENT_NOT_FOUND", f"no provider offers "
                                          f"{component}", entity=component)])
        if not any(parsed.allows(r) for r in releases):
            raise ComponentError([problem("COMPONENT_VERSION_CONFLICT", f"no release of "
                                          f"{component} meets {constraint}", entity=component,
                                          expected=constraint, observed=releases)])
        data = self.manifest()
        data["requires"][component] = constraint
        if assembly:
            members = data["assemblies"].setdefault(assembly, [])
            if component not in members:
                members.append(component)
        data["requires"] = dict(sorted(data["requires"].items()))
        self._write_manifest(data)
        return data

    def resolve(self, write: bool = True, accept_review: bool = False) -> Plan:
        """Choose releases for the workcell, keeping what the lock has where it still fits.
        A locked release whose content changed under the same number is an identity change:
        it is written only with ``accept_review``."""
        manifest = self.manifest()
        current = self._current()
        resolved = solve(self.registry, manifest["requires"], self._prefer(current),
                         schemas=self.schemas)
        new = lock_of(resolved, manifest["requires"])
        plan = self._plan(current, new, manifest, resolved.notes)
        if write:
            self._review(plan, accept_review)
            self._write_lock(new)
            plan.applied = True
        return plan

    def restore(self) -> list[dict[str, Any]]:
        """Frozen: the locked releases as they are, each checked; never another release.
        Returns the inventory: id, release, revision, provider and the files checked."""
        manifest = self.manifest()
        current = self.lock()
        if current is None:
            raise ComponentError([problem("COMPONENT_LOCK_MISSING", f"there is no {LOCK}",
                                          next_action="Resolve once, then commit the lock.")])
        found: list[Diagnostic] = []
        if current["requires"] != dict(sorted(manifest["requires"].items())):
            found.append(problem(
                "COMPONENT_LOCK_STALE", f"{WORKCELL} asks for other components than the lock",
                expected=current["requires"], observed=manifest["requires"],
                next_action="Resolve and review the change, or restore the workcell file."))
        inventory = []
        locked = {p["id"]: p for p in current["packages"]}
        for entry in current["packages"]:
            component = entry["id"]
            provider = self.registry.provider(component)
            item = self.registry.get(component, entry["release"]) if provider else None
            if item is None:
                down = getattr(provider, "unavailable", lambda: None)()
                if down is not None:
                    found.append(down.model_copy(update={"entity": component,
                                                         "evidence": f"source {down.entity}"}))
                    continue
                problems = [d for d in self.registry.problems() if d.entity == component]
                found.append(problem(
                    "COMPONENT_LOCK_CHANGED" if problems else "COMPONENT_LOCK_MISSING",
                    f"{component} {entry['release']} is locked, but no provider here has it "
                    "as it was" if problems else f"{component} {entry['release']} is locked, "
                    "but no provider here has it", "artifact" if problems else "environment",
                    entity=component,
                    expected=entry["revision"], evidence="; ".join(
                        f"{d.code}: {d.message}" for d in problems[:3]) or None,
                    next_action="Make the locked release available; frozen mode never picks "
                                "another one."))
                continue
            if item.revision != entry["revision"]:
                found.append(problem(
                    "COMPONENT_LOCK_CHANGED", f"{component} {entry['release']} is not the "
                    "release that was locked", "artifact", entity=component,
                    expected=entry["revision"], observed=item.revision,
                    next_action="Restore the original release, or update the lock "
                                "intentionally and review the change."))
                continue
            for dependency, release in entry["dependencies"].items():
                if locked.get(dependency, {}).get("release") != release:
                    found.append(problem("COMPONENT_LOCK_INVALID", f"{component} needs "
                                         f"{dependency} {release}, which the lock lacks",
                                         "artifact", entity=component))
            if item.folder is not None:
                try:
                    check_assets(item)
                except ComponentError as error:
                    found += error.diagnostics
                    continue
            row = {"id": component, "release": item.release, "revision": item.revision,
                   "provider": item.provider, "files": len(item.assets)}
            gone = getattr(provider, "withdrawn", lambda *_: None)(component, item.release)
            if gone is not None:  # restored as pinned, with a warning; never changed
                row["withdrawn"] = gone
            inventory.append(row)
        if found:
            raise ComponentError(found)
        return inventory

    def explain(self, component: str) -> dict[str, Any]:
        """Why a component is in the lock: who asks for it, the chains from the workcell,
        and what was chosen."""
        component = normal_id(component)
        current = self.lock()
        if current is None:
            raise ComponentError([problem("COMPONENT_LOCK_MISSING", f"there is no {LOCK}")])
        packages = {p["id"]: p for p in current["packages"]}
        entry = packages.get(component)
        if entry is None:
            raise ComponentError([problem("COMPONENT_NOT_LOCKED", f"{component} is not in "
                                          "the lock", entity=component)])
        asks: dict[str, list[Any]] = {}
        from .solver import Ask

        for c, constraint in current["requires"].items():
            asks.setdefault(c, []).append(Ask(constraint, ROOT))
        for p in packages.values():
            item = self.registry.get(p["id"], p["release"])
            wanted = item.dependencies if item is not None else {
                d: "=" + r for d, r in p["dependencies"].items()}
            for dependency in p["dependencies"]:
                asks.setdefault(dependency, []).append(
                    Ask(wanted.get(dependency, "*"), f"{p['id']}@{p['release']}"))
        manifest = self.manifest()
        return {"id": component, "release": entry["release"], "revision": entry["revision"],
                "provider": entry["provider"],
                "asked": [{"requested_by": a.by, "constraint": a.constraint,
                           "chain": chain(asks, a.by) + [f"{component}@{entry['release']}"]}
                          for a in sorted(asks.get(component, []), key=lambda a: a.by)],
                "dependencies": entry["dependencies"],
                "assemblies": sorted(n for n, m in manifest["assemblies"].items()
                                     if component in closure(current, m)),
                "releases_offered": self.registry.releases(component)}

    def update(self, component: str, constraint: str | None = None, apply: bool = False,
               accept_review: bool = False) -> Plan:
        """Let one component move: stage the new lock and show what changes. Other entries
        keep their locked release unless the move needs them changed. Writes only with
        ``apply``; a change of identity (same release, other content; or other type, frames
        or interfaces) needs ``accept_review`` too."""
        component = normal_id(component)
        manifest = self.manifest()
        current = self._current()
        if current is None:
            raise ComponentError([problem("COMPONENT_LOCK_MISSING", f"there is no {LOCK}")])
        if component not in {p["id"] for p in current["packages"]}:
            raise ComponentError([problem("COMPONENT_NOT_LOCKED", f"{component} is not in "
                                          "the lock", entity=component)])
        requires = dict(manifest["requires"])
        if constraint is not None:
            if component not in requires:
                raise ComponentError([problem(
                    "COMPONENT_NOT_REQUIRED", f"{component} is asked for by other "
                    "components, not by the workcell; update the one that asks for it",
                    entity=component)])
            requires[component] = constraint
        resolved = solve(self.registry, requires, self._prefer(current), release=component,
                         schemas=self.schemas)
        new = lock_of(resolved, requires)
        plan = self._plan(current, new, manifest | {"requires": requires}, resolved.notes)
        if apply:
            self._review(plan, accept_review)
            if constraint is not None:
                self._write_manifest(manifest | {"requires": dict(sorted(requires.items()))})
            self._write_lock(new)
            plan.applied = True
        return plan

    def history(self) -> list[dict[str, Any]]:
        folder = self.folder / HISTORY
        found = []
        for path in sorted(folder.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            found.append({"entry": int(path.stem), "digest": data.get("digest"),
                          "packages": {p["id"]: p["release"] for p in data.get("packages", [])}})
        return found

    def rollback(self, entry: int | None = None) -> Plan:
        """Make an earlier lock current again (the one before the current, by default). The
        workcell file follows the lock's requirements, so frozen restore builds it again."""
        current = self.lock()
        entries = self.history()
        if entry is None:
            earlier = [e for e in entries if current is None or e["digest"] != current["digest"]]
            if current is not None:
                index = max((i for i, e in enumerate(entries)
                             if e["digest"] == current["digest"]), default=len(entries))
                earlier = [e for e in entries[:index] if e["digest"] != current["digest"]]
            if not earlier:
                raise ComponentError([problem("COMPONENT_NO_EARLIER_LOCK",
                                              "there is no earlier lock to go back to")])
            entry = earlier[-1]["entry"]
        path = self.folder / HISTORY / f"{entry:06d}.json"
        if not path.is_file():
            raise ComponentError([problem("COMPONENT_NO_EARLIER_LOCK", f"there is no lock "
                                          f"{entry} in the history", observed=entry)])
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("digest") != digest(data):
            raise ComponentError([problem("COMPONENT_LOCK_INVALID", f"history entry {entry} "
                                          "is damaged", "artifact")])
        manifest = self.manifest()
        plan = self._plan(current, data, manifest, [])
        self._write_manifest(manifest | {"requires": data["requires"]})
        self._write_lock(data)
        plan.applied = True
        return plan

    def bundle(self, destination: Path) -> dict[str, Any]:
        """Copy the locked components whose terms allow it into a new folder. A component that
        is blocked, or whose terms are unknown, keeps only its requirement: id, release,
        revision, origins and the hashes of its assets, never its geometry."""
        self.restore()
        current = self.lock()
        assert current is not None
        destination = Path(destination)
        if destination.exists() and any(destination.iterdir()):
            raise ComponentError([problem("OUTPUT_EXISTS", f"{destination.name} is not empty",
                                          "policy")])
        destination.mkdir(parents=True, exist_ok=True)
        bundled, required = [], []
        for entry in current["packages"]:
            item = self.registry.get(entry["id"], entry["release"])
            assert item is not None
            policy = entry["redistribution"].get("policy", "unknown")
            if policy == "allowed" and item.folder is not None:
                into = destination / "components" / item.namespace / item.name / item.release
                for asset in item.assets:
                    (into / asset.path).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(item.folder / asset.path, into / asset.path)
                shutil.copyfile(item.folder / "component.json", into / "component.json")
                bundled.append({"id": entry["id"], "release": entry["release"],
                                "files": len(item.assets)})
            else:
                required.append({"id": entry["id"], "release": entry["release"],
                                 "revision": entry["revision"], "policy": policy,
                                 "redistribution": entry["redistribution"],
                                 "origins": entry["origins"],
                                 "assets": entry["assets"]})
        _write(destination / LOCK, dumps(current))
        _write(destination / "requirements.json", dumps({
            "schema": "rdsa.component-requirements", "version": VERSION,
            "note": "These components are needed but not included: get each from its origin "
                    "and check it against the revision and asset hashes.",
            "components": required}))
        return {"bundled": bundled, "required": required}

    # Helpers ------------------------------------------------------------------------------

    @staticmethod
    def _review(plan: Plan, accept_review: bool) -> None:
        if plan.review_required and not accept_review:
            raise ComponentError([problem(
                "COMPONENT_REVIEW_REQUIRED", "this changes the identity of a locked "
                "component; review the changes, then apply with accept_review", "policy",
                observed=[c for c in plan.changes["changed"] if c["identity_changed"]],
                next_action="Show the user the changes; nothing was written.")])

    def _current(self) -> dict[str, Any] | None:
        return self.lock()

    @staticmethod
    def _prefer(lock: Mapping[str, Any] | None) -> dict[str, tuple[str, str]]:
        return {p["id"]: (p["release"], p["revision"]) for p in (lock or {}).get("packages", [])}

    def _plan(self, old: Mapping[str, Any] | None, new: dict[str, Any],
              manifest: Mapping[str, Any], notes: list[Diagnostic]) -> Plan:
        changes = diff(old, new)
        moved = {c["id"] for group in changes.values() for c in group}
        affected = sorted(name for name, members in manifest.get("assemblies", {}).items()
                          if (closure(old, members) | closure(new, members)) & moved)
        review = any(c["identity_changed"] for c in changes["changed"])
        return Plan(new, changes, affected, review, notes=list(notes))
