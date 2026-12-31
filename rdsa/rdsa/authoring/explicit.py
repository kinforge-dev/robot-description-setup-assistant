"""Explicit joints: a kinematic chain written as joints with origins and axes (#295).

A RobotDefinition is already the explicit form; this module only takes in a closed chain,
which a tree cannot hold, without losing it: ``retain_closed_chain`` moves each joint that gives
a link a second parent into ``extensions["rdsa.closed_chain"]``, as it was written, and reports
it. The draft can then be saved, and readiness answers DEFINITION_CLOSED_CHAIN for every
profile until the loop is modelled another way.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from rdsa.contracts.definition import CLOSED_CHAIN
from rdsa.contracts.diagnostics import Diagnostic


def retain_closed_chain(document: Mapping[str, Any]) -> tuple[dict[str, Any], list[Diagnostic]]:
    out = dict(document)
    joints = list(document.get("joints") or [])
    seen: set[Any] = set()
    kept, closing, found = [], [], []
    for i, joint in enumerate(joints):
        child = joint.get("child") if isinstance(joint, Mapping) else None
        if child is not None and child in seen:
            closing.append(joint)
            found.append(Diagnostic(
                code="DEFINITION_CLOSED_CHAIN", path=f"joints[{i}].child", entity=joint.get("id"),
                message=f"{joint.get('id')} gives {child} a second parent: a closed chain",
                next_action="It is kept under extensions.rdsa.closed_chain and not used."))
        else:
            if child is not None:
                seen.add(child)
            kept.append(joint)
    if closing:
        out["joints"] = kept
        out["extensions"] = {**dict(document.get("extensions") or {}),
                             CLOSED_CHAIN: [*((document.get("extensions") or {})
                                              .get(CLOSED_CHAIN) or []), *closing]}
    return out, found
