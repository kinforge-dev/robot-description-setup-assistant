"""diagnose_description: Robot Doctor (#311).

An operation of every interface (#467); rdsa.mcp.tools still names it."""
from __future__ import annotations

from rdsa.contracts.diagnostics import Diagnostic
from rdsa.doctor import DoctorInput, DoctorReport
from rdsa.operations import (
    Envelope,
    Needs,
    Operation,
    register,
    short,
)
from rdsa.operations.session import Context

Tool = Operation


# diagnose_description: Robot Doctor (#311) -----------------------------------------------------

def diagnose_description(context: Context, args: DoctorInput) -> Envelope:
    from rdsa.doctor import diagnose

    found = diagnose(context.folders(write=False), args)
    if found.needs_choice:
        question = (f"{args.path} holds {len(found.entry_points)} descriptions; which one should "
                    "Doctor diagnose?")
        return Envelope[DoctorReport](
            status="needs_input", summary=short(question), result=found,
            needs=Needs(field="entry", question=question, options=list(found.entry_points)))
    primary = {f.id for f in found.findings if f.id in found.primary}
    shown = [f for f in found.findings if f.id in primary]
    return Envelope[DoctorReport](
        status="ok", summary=short(found.summary),
        diagnostics=[Diagnostic(code=f.code, severity=f.severity, message=f.message,
                                path=f.path, entity=f.entity, role=f.role,
                                category=f.category, observed=f.observed, unit=f.unit,
                                evidence=f.evidence, next_action=f.next_action)
                     for f in shown[:20]],
        result=found)


register(Tool(
    name="diagnose_description", title="Robot Doctor: diagnose a robot description",
    description="Diagnoses a URDF, a ROS 2 package folder or ZIP under the input folder in one "
    "report: inspect_description's static checks grouped into structure, resources, "
    "kinematics, physical and target; probable primary faults and the findings they cause; "
    "stable finding ids (dx_...) that the CLI and web app share; and the plan_repair kind and "
    "inputs that can address a finding. Runs nothing of the package. profiles, such as "
    "mujoco, start a reviewed runtime on a staged copy only when named, and a missing runtime "
    "is not_run. compare_with lists what a staged repair resolved, kept and introduced.",
    input=DoctorInput, output=DoctorReport, run=diagnose_description, slow=True))
