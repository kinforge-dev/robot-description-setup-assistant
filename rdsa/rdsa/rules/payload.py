"""Payload rules (#242), shared with the browser (frontend/src/payload.ts).

Five quantities are kept apart, because each one answers another question:

- an arm's **rated payload**: what the data sheet lets it carry at its flange;
- a gripper's **rated payload**: what it can hold;
- the **tool mass**: what the gripper weighs, carried by the arm;
- **adapter masses**: plates and changers between flange and gripper, carried by the arm;
- the **workpiece mass**: what the gripper holds, carried by both.

A search for "an arm of 10 kg" is about the first; "a 10 kg workpiece" is about the last, and
the arm then carries workpiece, tool and adapters. When a request does not say which, the
answer is a question, never a guess.

The rules compare only masses with ratings. Centre of mass, moments, speed and the grasp itself
decide too, and the data for them is not in the catalog: they are always reported as not
checked, never as passed.

frontend/src/__tests__/payloadCases.json holds the cases of rdsa/test/test_payload.py, which the
browser's tests run through the same rules (RDSA_WRITE_CASES=1 writes it).
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rdsa.contracts.diagnostics import Check, Diagnostic

EPSILON = 1e-9  # kg: equal is allowed, a gram over is not
Meaning = Literal["rated_payload", "workpiece_mass", "unspecified"]


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Adapter(Rules):
    id: str
    mass_kg: float | None = Field(default=None, ge=0, description="None: not known")


class Terms(Rules):
    """What is known. None is unknown, never zero."""

    arm: str | None = None
    arm_rated_payload_kg: float | None = Field(default=None, ge=0)
    gripper: str | None = None
    gripper_rated_payload_kg: float | None = Field(default=None, ge=0)
    tool_mass_kg: float | None = Field(default=None, ge=0)
    adapters: tuple[Adapter, ...] = ()
    workpiece_mass_kg: float | None = Field(default=None, ge=0)
    required_rated_payload_kg: float | None = Field(
        default=None, ge=0, description="The arm rating the task asks for (a search filter)")


class Payload(Rules):
    checks: tuple[Check, ...]
    carried_lower_bound_kg: float = Field(
        description="What the arm carries at least: the known masses, adding up")
    missing_terms: tuple[str, ...] = Field(description="Masses the arm carries that are unknown")
    unchecked: tuple[str, ...] = Field(description="What decides too and is not checked here")


UNCHECKED = ("centre of mass offset", "moments at the flange", "speed and acceleration",
             "grip force and friction on the workpiece", "bolt pattern of each mounting")


def check(terms: Terms) -> Payload:
    """The gripper against the workpiece, and the arm against everything it carries."""
    checks: list[Check] = []
    gripper = terms.gripper or "the gripper"
    arm = terms.arm or "the arm"

    # A rating asked for: about the arm only, and no claim about any object.
    wanted, rating = terms.required_rated_payload_kg, terms.arm_rated_payload_kg
    if wanted is not None and terms.arm is not None:
        if rating is None:
            checks.append(Check(id="rated_payload", status="unknown",
                                summary=f"the rated payload of {arm} is not known"))
        elif rating + EPSILON < wanted:
            checks.append(Check(id="rated_payload", status="fail", summary=(
                f"{arm} is rated {rating:g} kg, the task asks for {wanted:g} kg"), diagnostics=(
                    Diagnostic(code="ARM_RATED_PAYLOAD_BELOW_TASK", entity=terms.arm, role="arm",
                               message=f"{arm} is rated for {rating:g} kg, less than the "
                                       f"{wanted:g} kg the task asks for",
                               observed=rating, expected=f">= {wanted:g}", unit="kg",
                               next_action="Search for arms with min_rated_payload_kg set."),)))
        else:
            checks.append(Check(id="rated_payload", status="pass", summary=(
                f"{arm} is rated {rating:g} kg; the task asks for {wanted:g} kg. This says "
                "nothing about a particular workpiece.")))

    # The gripper holds the workpiece; its own mass does not count against its rating.
    if terms.gripper is None or terms.workpiece_mass_kg is None:
        checks.append(Check(id="gripper_payload", status="not_run", required=False,
                            summary="no workpiece mass given" if terms.gripper else
                            "no gripper"))
    elif terms.gripper_rated_payload_kg is None:
        checks.append(Check(id="gripper_payload", status="unknown", summary=(
            f"the rated payload of {gripper} is not known"), diagnostics=(Diagnostic(
                code="GRIPPER_PAYLOAD_UNKNOWN", severity="warning", entity=terms.gripper,
                role="gripper", message=f"{gripper} has no rated payload in the catalog, so it "
                "cannot be compared with the workpiece",
                next_action="Give its rated payload from the data sheet."),)))
    elif terms.workpiece_mass_kg > terms.gripper_rated_payload_kg + EPSILON:
        checks.append(Check(id="gripper_payload", status="fail", summary=(
            f"{terms.workpiece_mass_kg:g} kg is more than {gripper} holds"), diagnostics=(
                Diagnostic(code="GRIPPER_PAYLOAD_EXCEEDED", entity=terms.gripper, role="gripper",
                           message=f"a {terms.workpiece_mass_kg:g} kg workpiece exceeds the "
                                   f"{terms.gripper_rated_payload_kg:g} kg rated payload of "
                                   f"{gripper}",
                           observed=terms.workpiece_mass_kg,
                           expected=f"<= {terms.gripper_rated_payload_kg:g}", unit="kg",
                           next_action="Choose a gripper rated for the workpiece; RDSA does not "
                                       "change the gripper or the load by itself."),)))
    else:
        checks.append(Check(id="gripper_payload", status="pass", summary=(
            f"{terms.workpiece_mass_kg:g} kg is within the {terms.gripper_rated_payload_kg:g} kg "
            f"rating of {gripper}")))

    # The arm carries the tool, the adapters and the workpiece.
    known: list[float] = []
    missing: list[str] = []
    if terms.gripper is not None:
        if terms.tool_mass_kg is None:
            missing.append(f"mass of {gripper}")
        else:
            known.append(terms.tool_mass_kg)
    for adapter in terms.adapters:
        if adapter.mass_kg is None:
            missing.append(f"mass of {adapter.id}")
        else:
            known.append(adapter.mass_kg)
    if terms.workpiece_mass_kg is None:
        missing.append("mass of the workpiece")
    else:
        known.append(terms.workpiece_mass_kg)
    bound = round(sum(known), 9)
    rating = terms.arm_rated_payload_kg
    if terms.arm is None:
        checks.append(Check(id="arm_payload", status="not_run", required=False,
                            summary="no arm"))
    elif rating is None:
        checks.append(Check(id="arm_payload", status="unknown", summary=(
            f"the rated payload of {arm} is not known"), diagnostics=(Diagnostic(
                code="ARM_PAYLOAD_UNKNOWN", severity="warning", entity=terms.arm, role="arm",
                message=f"{arm} has no rated payload in the catalog",
                next_action="Give its rated payload from the data sheet."),)))
    elif bound > rating + EPSILON:
        before = " before " + " and ".join(missing) if missing else ""
        checks.append(Check(id="arm_payload", status="fail", summary=(
            f"at least {bound:g} kg on {arm}, rated {rating:g} kg"), diagnostics=(Diagnostic(
                code="ARM_PAYLOAD_EXCEEDED", entity=terms.arm, role="arm",
                message=f"{arm} would carry at least {bound:g} kg{before}, more than its "
                        f"{rating:g} kg rated payload",
                observed=bound, expected=f"<= {rating:g}", unit="kg",
                evidence="; ".join(_terms(terms)),
                next_action="Choose an arm with a higher rated payload, or a lighter tool or "
                            "workpiece."),)))
    elif missing:
        checks.append(Check(id="arm_payload", status="unknown", summary=(
            f"at least {bound:g} kg of {rating:g} kg; not known: {', '.join(missing)}"),
            diagnostics=(Diagnostic(
                code="PAYLOAD_TERMS_MISSING", severity="warning", entity=terms.arm, role="arm",
                message=f"{arm} carries at least {bound:g} kg of its {rating:g} kg, but "
                        f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} not known",
                observed=bound, expected=f"<= {rating:g}", unit="kg",
                evidence="not known: " + ", ".join(missing),
                next_action="Give the missing masses to complete the check."),)))
    else:
        checks.append(Check(id="arm_payload", status="pass", summary=(
            f"{bound:g} kg carried, {rating:g} kg rated")))
    return Payload(checks=tuple(checks), carried_lower_bound_kg=bound,
                   missing_terms=tuple(missing), unchecked=UNCHECKED)


def _terms(terms: Terms) -> list[str]:
    rows = []
    if terms.tool_mass_kg is not None:
        rows.append(f"{terms.gripper}: {terms.tool_mass_kg:g} kg")
    rows += [f"{a.id}: {a.mass_kg:g} kg" for a in terms.adapters if a.mass_kg is not None]
    if terms.workpiece_mass_kg is not None:
        rows.append(f"workpiece: {terms.workpiece_mass_kg:g} kg")
    return rows


class Question(Rules):
    field: str
    question: str
    options: tuple[str, ...]


def meaning_of(payload_kg: float, meaning: Meaning, field: str = "payload_meaning"
               ) -> dict[str, float] | Question:
    """A load the user named, as task fields; or the one question that decides it."""
    if meaning == "rated_payload":
        return {"min_rated_payload_kg": payload_kg}
    if meaning == "workpiece_mass":
        return {"workpiece_mass_kg": payload_kg}
    return Question(
        field=field,
        question=f"Is {payload_kg:g} kg the rated payload the arm must have, or the mass of "
                 "the workpiece the gripper must hold? A workpiece counts against the gripper's "
                 "rating, and with the gripper's own mass against the arm's.",
        options=("rated_payload", "workpiece_mass"))


def attachments(spec: object, kinds: dict[str, str | None]) -> tuple[Check, ...]:
    """One check per mounting. Frames that connect say nothing about bolts: the catalog holds
    no bolt patterns, so each mounting is unknown until someone confirms it."""
    found = []
    for instance in getattr(spec, "instances", ()):
        if instance.parent is None:
            continue
        where = f"{instance.parent.instance}.{instance.parent.frame}"
        found.append(Check(id=f"mounting:{instance.id}", status="unknown", summary=(
            f"{instance.id} on {where}: frames connect; bolt pattern not checked"),
            diagnostics=(Diagnostic(
                code="ATTACHMENT_EVIDENCE_MISSING", severity="info", entity=instance.id,
                role=kinds.get(instance.id) or None, path=f"instances[{instance.id}].parent",
                message=f"{instance.id} is joined to {where} as frames only; whether it bolts "
                        "on directly, or needs an adapter plate, is not documented here",
                next_action="Compare both bolt patterns (such as ISO 9409-1-50-4-M6) on the "
                            "data sheets, and add an adapter instance if they differ."),)))
    return tuple(found)


class TaskCheck(Rules):
    terms: Terms
    payload: Payload
    mounting: tuple[Check, ...]

    @property
    def checks(self) -> tuple[Check, ...]:
        return (*self.payload.checks, *self.mounting)

    @property
    def blocking(self) -> list[Diagnostic]:
        """What stops an export: a failed payload check."""
        return [d for c in self.payload.checks if c.status == "fail" for d in c.diagnostics]
