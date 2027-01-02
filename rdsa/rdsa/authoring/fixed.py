"""A fixed body as a RobotDefinition (#582): a pedestal, riser or table that holds the arm.

One link, named as the component, with no joint: its geometry and mass are added like any
other link's (edit_draft, or build_robot's bodies). The mount frame is the link frame, where
the body stands on its parent (world, or a carriage); ``top`` is the frame the next component
mounts on, with the role flange, so that the arm is placed on it as on any other flange.
"""
from __future__ import annotations

from rdsa.contracts import definition as D
from rdsa.contracts.diagnostics import Diagnostic
from rdsa.contracts.spec import Transform

IDENT = {"translation_m": [0.0, 0.0, 0.0], "rpy_rad": [0.0, 0.0, 0.0]}


def fixed_body(id: str, *, top: Transform | None, name: str = ""
               ) -> tuple[D.RobotDefinition | None, list[Diagnostic]]:
    if top is None:
        return None, [Diagnostic(
            code="ARGUMENT_MISSING", path="top", entity=id,
            message="a fixed body needs top: where the next component mounts, in its frame",
            next_action="Give top, such as the centre of a pedestal's top face: translation_m "
                        "[0, 0, <height>], rpy_rad [0, 0, 0]. Give it even when it is zero.")]
    document = {
        "schema": D.SCHEMA, "version": D.VERSION, "id": id, "name": name, "kind": "base",
        "links": [{"id": id, "name": name or id}], "joints": [], "root": id,
        "frames": [{"id": "mount", "role": "mount", "link": id, "transform": IDENT},
                   {"id": "top", "role": "flange", "link": id,
                    "transform": top.model_dump(exclude_none=True)}]}
    definition, found = D.validate(document)
    return (definition if not [d for d in found if d.severity == "error"] else None), found
