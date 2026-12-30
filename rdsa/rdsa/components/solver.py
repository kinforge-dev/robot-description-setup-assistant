"""Choose one release of every component a workcell needs, or say exactly why not (#320).

The solver is a small backtracking search over the releases each provider offers, newest
first, preferring the release a lock already holds so that a resolve changes nothing that did
not have to change. Every constraint carries who asked for it, so a conflict, a missing
component or a cycle comes back with each requester and the chain from the workcell to it.
Frozen mode does not search at all: it checks the locked releases as they are and refuses any
that is missing or changed.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from rdsa.contracts import definition as rd
from rdsa.contracts.diagnostics import Diagnostic

from .manifest import Component, ComponentError, problem, schema_problem
from .providers import Registry
from .version import Constraint

ROOT = "workcell"
STEPS = 20000
SCHEMAS = {rd.SCHEMA: rd.VERSION}


@dataclass(frozen=True)
class Ask:
    constraint: str
    by: str  # ROOT or <id>@<release>


@dataclass
class Resolved:
    packages: dict[str, Component] = field(default_factory=dict)
    asks: dict[str, list[Ask]] = field(default_factory=dict)  # id -> who asked, for what
    notes: list[Diagnostic] = field(default_factory=list)

    def requested_by(self, component: str) -> list[str]:
        return sorted({a.by.split("@")[0] if a.by != ROOT else ROOT
                       for a in self.asks.get(component, [])})

    def dependencies(self, component: str) -> dict[str, str]:
        found = self.packages[component]
        return {d: self.packages[d].release for d in sorted(found.dependencies)}


def chain(asks: Mapping[str, list[Ask]], by: str) -> list[str]:
    """From the workcell to a requester, by the first ask of each step."""
    path = [by]
    seen = set()
    while by != ROOT and by not in seen:
        seen.add(by)
        first = sorted(asks.get(by.split("@")[0], []), key=lambda a: a.by)
        if not first:
            break
        by = first[0].by
        path.append(by)
    return list(reversed(path))


def _requesters(asks: Mapping[str, list[Ask]], component: str,
                extra: list[Ask] = ()) -> list[dict[str, Any]]:  # type: ignore[assignment]
    found = []
    for ask in sorted({*asks.get(component, []), *extra}, key=lambda a: (a.by, a.constraint)):
        found.append({"requested_by": ask.by, "constraint": ask.constraint,
                      "chain": chain(asks, ask.by)})
    return found


def solve(registry: Registry, requires: Mapping[str, str],
          prefer: Mapping[str, tuple[str, str]] | None = None,
          release: str | None = None, schemas: Mapping[str, str] = SCHEMAS) -> Resolved:
    """Releases for ``requires`` (id -> constraint) and all they depend on. ``prefer`` holds the
    lock's (release, revision) by id; ``release`` names an id that may move off its lock (an
    update). Raises ComponentError with every requester of what could not be chosen."""
    prefer = dict(prefer or {})
    if release:
        prefer.pop(release, None)
    collisions = [d for d in registry.collisions]
    if collisions:
        raise ComponentError(collisions)
    asks: dict[str, list[Ask]] = {}
    for component, constraint in sorted(requires.items()):
        asks.setdefault(component, []).append(Ask(constraint, ROOT))
    failures: list[Diagnostic] = []
    notes: list[Diagnostic] = []
    steps = [0]

    def fail(diagnostic: Diagnostic) -> None:
        failures.append(diagnostic)

    def search(chosen: dict[str, Component], asks: dict[str, list[Ask]]) -> Resolved | None:
        steps[0] += 1
        if steps[0] > STEPS:
            raise ComponentError([problem("COMPONENT_RESOLUTION_TOO_COMPLEX", f"no answer "
                                          f"after {STEPS} steps", "input")])
        undecided = sorted(c for c in asks if c not in chosen)
        if not undecided:
            return Resolved(dict(chosen), {k: list(v) for k, v in asks.items()}, notes)
        component = undecided[0]
        wanted = asks[component]
        releases = registry.releases(component)
        if not releases:
            down = getattr(registry.provider(component), "unavailable", lambda: None)()
            if down is not None:  # its own source is down: no other is asked (#323)
                fail(down.model_copy(update={"entity": component, "observed": _requesters(
                    asks, component), "evidence": f"source {down.entity}"}))
                return None
            fail(problem("COMPONENT_NOT_FOUND", f"no provider offers {component}", "input",
                         entity=component, observed=_requesters(asks, component),
                         next_action="Add the provider that has it, or correct the id."))
            return None
        try:
            constraints = [Constraint.parse(a.constraint) for a in wanted]
        except ValueError as error:
            fail(problem("COMPONENT_CONSTRAINT_INVALID", str(error), entity=component,
                         observed=_requesters(asks, component)))
            return None
        allowed = [r for r in releases if all(c.allows(r) for c in constraints)]
        if not allowed:
            fail(problem("COMPONENT_VERSION_CONFLICT", f"no release of {component} meets "
                         "every constraint on it", "input", entity=component,
                         expected=[a.constraint for a in wanted], observed=_requesters(
                             asks, component), evidence=f"releases offered: {releases}",
                         next_action="Change one of the constraints, or publish a release "
                                     "that meets them all."))
            return None
        if component in prefer and prefer[component][0] in allowed:
            allowed.remove(prefer[component][0])
            allowed.insert(0, prefer[component][0])
        provider = registry.provider(component)
        for candidate in allowed:
            gone = getattr(provider, "withdrawn", lambda *_: None)(component, candidate)
            locked = prefer.get(component, ("", ""))[0] == candidate
            if gone is not None:
                note = problem("COMPONENT_RELEASE_WITHDRAWN", f"{component} {candidate} was "
                               f"withdrawn: {gone.get('reason', '')}", "input",
                               severity="warning", entity=component, observed=candidate,
                               next_action="Kept, because the lock pins it; update when you "
                                           "can." if locked else "Not chosen for a new lock.")
                if note not in notes:
                    notes.append(note)
                if not locked:
                    continue
            item = registry.get(component, candidate)
            if item is None:
                continue
            why = schema_problem(item, schemas)
            if why is not None:
                notes.append(why)
                continue
            for note in item.notes:
                if note not in notes:
                    notes.append(note)
            mine = f"{component}@{candidate}"
            grown = {k: list(v) for k, v in asks.items()}
            clash = None
            for dependency, constraint in sorted(item.dependencies.items()):
                ask = Ask(constraint, mine)
                grown.setdefault(dependency, []).append(ask)
                have = chosen.get(dependency)
                if have is not None and not Constraint.parse(constraint).allows(have.release):
                    clash = problem(
                        "COMPONENT_VERSION_CONFLICT", f"{mine} needs {dependency} "
                        f"{constraint}, but {have.release} was chosen for another requester",
                        "input", entity=dependency,
                        expected=[a.constraint for a in grown[dependency]],
                        observed=_requesters(grown, dependency),
                        next_action="Change one of the constraints, or publish a release "
                                    "that meets them all.")
                    break
            if clash is not None:
                fail(clash)
                continue
            found = search({**chosen, component: item}, grown)
            if found is not None:
                return found
        return None

    found = search({}, asks)
    if found is None:
        unique: dict[str, Diagnostic] = {}
        for d in failures:
            unique.setdefault(f"{d.code}{d.entity}{d.observed}", d)
        first = list(unique.values())
        raise ComponentError(first[:1] + [d for d in first[1:] if d.code != first[0].code
                                          or d.entity != first[0].entity][:4] + notes[:4])
    cycle = find_cycle(found)
    if cycle:
        raise ComponentError([problem(
            "COMPONENT_DEPENDENCY_CYCLE", "components depend on each other in a circle: "
            + " -> ".join(cycle), "input", entity=cycle[0], observed=[
                {"requested_by": f"{a}@{found.packages[a].release}", "needs": b}
                for a, b in zip(cycle, cycle[1:], strict=False)],
            next_action="Remove one of these dependencies; a component cannot need itself.")])
    return found


def find_cycle(resolved: Resolved) -> list[str]:
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(node: str) -> list[str]:
        state[node] = 1
        stack.append(node)
        for dependency in sorted(resolved.packages[node].dependencies):
            if dependency not in resolved.packages:
                continue
            if state.get(dependency) == 1:
                return stack[stack.index(dependency):] + [dependency]
            if dependency not in state:
                found = visit(dependency)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return []

    for node in sorted(resolved.packages):
        if node not in state:
            found = visit(node)
            if found:
                return found
    return []
